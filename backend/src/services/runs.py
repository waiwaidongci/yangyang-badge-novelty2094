import math
import uuid

from fastapi import HTTPException
from sqlalchemy import select

from src.constants.workflow import Decision, Role, RunStatus
from src.domain.project import SPEC, changed_basis_variants
from src.models.dataset import Dataset
from src.models.review import Review
from src.models.run import Run
from src.services.audit import record
from src.services.catalog import get_dataset, rows_checksum
from src.services.queue import notify_worker
from src.utils.time import utc_stamp


def run_info(run, review):
    fields = ('id', 'label', 'dataset_id', 'created_at', 'status', 'settings')
    info = {**{key: getattr(run, key) for key in fields},
            'decision': review.decision if review else None,
            'version': getattr(run, 'version', 1),
            'root_id': getattr(run, 'root_id', None),
            'parent_id': getattr(run, 'parent_id', None),
            'stale': getattr(run, 'stale', False),
            'basis_complete': getattr(run, 'basis_complete', True),
            'scoped_variants': getattr(run, 'scoped_variants', None)}
    return info


def list_runs(session, actor):
    statement = select(Run, Review).outerjoin(Review, Run.id == Review.run_id).order_by(Run.id.desc()).limit(100)
    if actor.role == Role.VIEWER:
        statement = statement.where(Review.decision == Decision.APPROVED)
    return [run_info(run, review) for run, review in session.execute(statement)]


def get_run(session, run_id, actor):
    run = session.get(Run, run_id)
    review = session.get(Review, run_id)
    if run is None or (actor.role == Role.VIEWER and (not review or review.decision != Decision.APPROVED)):
        raise LookupError('找不到可查看的运行')
    return run, review


def validate_settings(settings):
    parameters = {item['key']: item for item in SPEC['settings']}
    if settings.keys() - parameters.keys():
        raise ValueError('存在本项目未定义的运行参数')
    checked = {}
    for key, parameter in parameters.items():
        value = settings.get(key, parameter['default'])
        if not math.isfinite(value) or not parameter['min'] <= value <= parameter['max']:
            raise ValueError(f"{parameter['label']}超出范围")
        if parameter['step'] == 1 and value != int(value):
            raise ValueError(f"{parameter['label']}必须是整数")
        checked[key] = int(value) if parameter['step'] == 1 else value
    return checked


def create_run(session, payload, actor):
    dataset = get_dataset(session, payload.dataset_id)
    settings = validate_settings(payload.settings)
    run = Run(label=payload.label, dataset_id=payload.dataset_id, created_by=actor.id,
              created_at=utc_stamp(), status=RunStatus.QUEUED, settings=settings,
              root_id=None, parent_id=None, version=1,
              dataset_revision=int(dataset.revision or 1),
              basis_checksum=rows_checksum(dataset.rows),
              basis_complete=True, stale=False)
    session.add(run)
    session.flush()
    run.root_id = run.id
    record(session, 'run.queued', run.id, actor.id)
    session.commit()
    notify_worker()
    return run_info(run, None)


def export_table(session, run_id, key, actor):
    run, review = get_run(session, run_id, actor)
    if review is None or review.decision != Decision.APPROVED:
        raise HTTPException(409, '复核通过后可下载正式 CSV')
    source = review.snapshot if getattr(review, 'snapshot', None) else run.result
    for table in (source or {}).get('tables', []):
        if table['key'] == key:
            return table
    raise LookupError('找不到结果表')


def signed_csv(session, run_id, key, actor):
    """Return the exact CSV bytes frozen at approval time, if available."""
    run, review = get_run(session, run_id, actor)
    if review is None or review.decision != Decision.APPROVED:
        return None
    artifacts = getattr(review, 'artifacts', None) or {}
    content = artifacts.get(key)
    if content is None:
        return None
    return f'run-{run_id}-{key}.csv', content


def current_basis_is_current(session, run):
    dataset = session.get(Dataset, run.dataset_id)
    if dataset is None:
        return False
    actual = rows_checksum(dataset.rows)
    return not run.basis_checksum or actual == run.basis_checksum


def assert_releasable(session, run):
    if run.status != RunStatus.COMPLETED or not run.result:
        raise HTTPException(409, '仅已完成且依据齐全的新版交接单可签核')
    if not getattr(run, 'basis_complete', True) or not run.result.get('basis_complete', True):
        raise HTTPException(409, '新版测算依据尚未齐全，请等待重算完成')
    dataset = session.get(Dataset, run.dataset_id)
    if dataset is None:
        raise HTTPException(409, '来源台账不存在，交接依据不完整')
    # Compare the reference/calibration fingerprints embedded in the result, not
    # merely the run header; this rejects a current-token worker fed stale rows.
    stale_variants = changed_basis_variants(dataset.rows, run.result)
    if stale_variants:
        run.stale = True
        raise HTTPException(409, '测算依据不是最新参照或校准读数，请重算涉及版型后签核')
    if run.basis_checksum and rows_checksum(dataset.rows) != run.basis_checksum:
        run.stale = True
        raise HTTPException(409, '台账已有更正，请使用依据齐全的最新新版交接单')


def determine_scoped_variants(session, run, dataset, payload=None):
    payload = payload or {}
    explicit = payload.get('variants') or payload.get('clip_variants') or payload.get('changed_variants')
    if explicit is not None:
        if not isinstance(explicit, list) or not all(isinstance(item, str) for item in explicit):
            raise ValueError('涉及版型必须是字符串数组')
        return sorted(set(explicit)) or []
    if payload.get('all_variants') is True:
        return None

    from src.models.correction import RecordCorrection
    corrections = session.scalars(select(RecordCorrection).where(
        RecordCorrection.dataset_id == dataset.id,
        RecordCorrection.revision > int(run.dataset_revision or 1))).all()
    variants = {variant for correction in corrections
                for variant in (correction.changed_variants or [])}
    if variants:
        return sorted(variants)

    detected = changed_basis_variants(dataset.rows, run.result or {})
    return detected or []


def recompute_run(session, run_id, payload, actor):
    if payload is None:
        payload = {}
    elif hasattr(payload, 'model_dump'):
        payload = payload.model_dump(exclude_unset=True)
    elif not isinstance(payload, dict):
        payload = dict(payload)
    run = session.scalar(select(Run).where(Run.id == run_id).with_for_update())
    if run is None:
        raise LookupError('找不到运行')
    dataset = get_dataset(session, run.dataset_id)
    variants = determine_scoped_variants(session, run, dataset, payload)
    settings = validate_settings(payload.get('settings', run.settings or {})) if payload.get('settings') else run.settings

    actor_id = getattr(actor, 'id', None)
    existing_review = session.get(Review, run_id)
    if existing_review is not None:
        # A signed/reviewed handoff is immutable; correction-driven work starts a child version.
        child = Run(label=payload.get('label', run.label), dataset_id=run.dataset_id,
                    created_by=actor_id or run.created_by, created_at=utc_stamp(),
                    status=RunStatus.QUEUED,
                    settings=settings, root_id=run.root_id or run.id, parent_id=run.id,
                    version=int(run.version or 1) + 1,
                    dataset_revision=int(dataset.revision or 1),
                    basis_checksum=rows_checksum(dataset.rows), scoped_variants=variants,
                    job_token=str(uuid.uuid4()), basis_complete=False, stale=True)
        session.add(child)
        session.flush()
        record(session, 'run.recompute_queued', child.id, actor_id)
        session.commit()
        notify_worker()
        return run_info(child, None)

    run.version = int(run.version or 1) + 1
    run.dataset_revision = int(dataset.revision or 1)
    run.basis_checksum = rows_checksum(dataset.rows)
    run.scoped_variants = variants
    run.job_token = str(uuid.uuid4())
    run.basis_complete = False
    run.stale = True
    run.status = RunStatus.QUEUED
    run.error = None
    record(session, 'run.recompute_queued', run.id, actor_id)
    session.commit()
    notify_worker()
    session.refresh(run)
    return run_info(run, None)


# Compatibility vocabulary for callers naming the operation rather than the record.
recompute = recompute_run
request_recompute = recompute_run
create_recompute = recompute_run
