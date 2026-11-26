from sqlalchemy import select

from src.constants.workflow import RunStatus
from src.domain.records import FIELDS, normalize_rows
from src.domain.settings import COLUMNS
from src.models.correction import RecordCorrection
from src.models.dataset import Dataset
from src.models.review import Review
from src.models.run import Run
from src.services.audit import record
from src.services.catalog import rows_checksum
from src.utils.csv_files import read_rows
from src.utils.time import utc_stamp

CORRECTABLE = set(FIELDS) | {'bench_lot', 'partition', 'clip_variant'}
_CONTAINERS = ('readings', 'values', 'changes', 'update', 'updates', 'data',
               'fields', 'correction', 'corrected_row', 'new', 'new_values', 'row')


def _mark_stale_runs(session, dataset_id):
    runs = list(session.scalars(select(Run).where(Run.dataset_id == dataset_id)))
    run_ids = []
    for run in runs:
        run.stale = True
        run_ids.append(run.id)
        has_review = session.get(Review, run.id) is not None
        if run.status == RunStatus.COMPLETED and not has_review:
            run.status = RunStatus.STALE
    return run_ids


def _auto_recompute(session, run_ids, changed_variants, actor, payload):
    if payload.get('recompute', True) is False or not changed_variants:
        return []
    from src.services.runs import recompute_run
    recomputed = []
    for run_id in run_ids:
        # Reviewed handoffs have frozen snapshots and are never mutated in place.
        if session.get(Review, run_id) is not None:
            continue
        info = recompute_run(session, run_id, {'variants': changed_variants}, actor)
        recomputed.append(info['id'])
    return recomputed


def correction_info(item):
    return {
        'id': item.id,
        'dataset_id': item.dataset_id,
        'part_id': item.part_id,
        'revision': item.revision,
        'old_row': item.old_row,
        'new_row': item.new_row,
        'changed_variants': item.changed_variants,
        'reason': item.reason,
        'actor_id': item.actor_id,
        'created_at': item.created_at,
    }


def extract_updates(payload):
    updates = {}
    for key in CORRECTABLE:
        if key in payload:
            updates[key] = payload[key]
    for container in _CONTAINERS:
        value = payload.get(container)
        if isinstance(value, dict):
            updates.update({key: value[key] for key in CORRECTABLE if key in value})
    return updates


def correct_many(session, dataset_id, items, actor, payload=None):
    """Apply several part corrections under one dataset revision."""
    payload = payload or {}
    if isinstance(items, dict):
        items = [items]
    if not isinstance(items, list) or not items:
        raise ValueError('批量更正必须包含至少一条 corrections')

    dataset = session.scalar(select(Dataset).where(Dataset.id == dataset_id).with_for_update())
    if dataset is None:
        raise LookupError('找不到来源台账')

    rows = [dict(row) for row in dataset.rows]
    index_by_part = {row['part_id']: index for index, row in enumerate(rows)}
    pending_records = []
    changed_variants = set()
    next_revision = int(dataset.revision or 1) + 1
    stamp = utc_stamp()

    for item in items:
        if not isinstance(item, dict):
            raise ValueError('每条更正必须是对象')
        part_id = item.get('part_id')
        if not isinstance(part_id, str) or part_id not in index_by_part:
            raise LookupError(f'找不到需要更正的扣件记录：{part_id}')
        updates = extract_updates(item)
        if not updates:
            continue
        index = index_by_part[part_id]
        old_row = dict(rows[index])
        rows[index] = {**old_row, **updates}
        pending_records.append((part_id, old_row, item.get('reason') or item.get('note')))

    if not pending_records:
        raise ValueError('没有需要更正的参照或校准读数')

    normalized = normalize_rows(rows)
    for offset, (part_id, old_row, reason) in enumerate(pending_records):
        new_row = normalized[index_by_part[part_id]]
        variants = sorted({old_row['clip_variant'], new_row['clip_variant']})
        changed_variants.update(variants)
        session.add(RecordCorrection(
            dataset_id=dataset.id, part_id=part_id, revision=next_revision,
            old_row=old_row, new_row=new_row, changed_variants=variants,
            reason=reason or payload.get('reason') or payload.get('note'),
            actor_id=getattr(actor, 'id', None), created_at=stamp))

    dataset.revision = next_revision
    dataset.rows = normalized
    dataset.checksum = rows_checksum(normalized)
    stale_run_ids = _mark_stale_runs(session, dataset.id)
    record(session, 'dataset.corrected', dataset.id, getattr(actor, 'id', None))
    session.commit()
    recomputed_run_ids = _auto_recompute(
        session, stale_run_ids, sorted(changed_variants), actor, payload)
    return {
        'dataset_id': dataset.id, 'dataset_revision': dataset.revision,
        'checksum': dataset.checksum, 'correction_count': len(pending_records),
        'changed_variants': sorted(changed_variants),
        'stale_run_ids': stale_run_ids, 'recomputed_run_ids': recomputed_run_ids,
    }


def correct_record(session, dataset_id, part_id, payload, actor):
    dataset = session.scalar(select(Dataset).where(Dataset.id == dataset_id).with_for_update())
    if dataset is None:
        raise LookupError('找不到来源台账')

    supplied_part = payload.get('part_id')
    if supplied_part is not None and supplied_part != part_id:
        raise ValueError('路径中的扣件编号与更正记录不一致')

    updates = extract_updates(payload)
    if not updates:
        raise ValueError('没有需要更正的参照或校准读数')

    rows = [dict(row) for row in dataset.rows]
    index = next((i for i, row in enumerate(rows) if row['part_id'] == part_id), None)
    if index is None:
        raise LookupError('找不到需要更正的扣件记录')

    old_row = dict(rows[index])
    rows[index] = {**old_row, **updates}
    # Full-ledger validation preserves lot partition and duplicate-part checks.
    normalized = normalize_rows(rows)
    new_row = normalized[index]

    dataset.revision = int(dataset.revision or 1) + 1
    dataset.rows = normalized
    dataset.checksum = rows_checksum(normalized)

    changed_variants = sorted({old_row['clip_variant'], new_row['clip_variant']})
    reason = payload.get('reason') or payload.get('note')
    correction = RecordCorrection(
        dataset_id=dataset.id, part_id=part_id, revision=dataset.revision,
        old_row=old_row, new_row=new_row, changed_variants=changed_variants,
        reason=reason, actor_id=getattr(actor, 'id', None), created_at=utc_stamp())
    session.add(correction)

    stale_run_ids = _mark_stale_runs(session, dataset.id)

    session.flush()
    record(session, 'dataset.corrected', dataset.id, getattr(actor, 'id', None))
    session.commit()
    recomputed_run_ids = _auto_recompute(
        session, stale_run_ids, changed_variants, actor, payload)
    return {
        'dataset_id': dataset.id,
        'dataset_revision': dataset.revision,
        'checksum': dataset.checksum,
        'correction': correction_info(correction),
        'changed_variants': changed_variants,
        'stale_run_ids': stale_run_ids,
        'recomputed_run_ids': recomputed_run_ids,
    }


def replace_dataset_csv(session, dataset_id, payload, actor):
    """Correct many readings at once by uploading a replacement ledger CSV."""
    dataset = session.scalar(select(Dataset).where(Dataset.id == dataset_id).with_for_update())
    if dataset is None:
        raise LookupError('找不到来源台账')
    csv_text = payload.get('csv') if isinstance(payload, dict) else None
    if isinstance(csv_text, str) and csv_text:
        raw_rows = read_rows(csv_text, COLUMNS)
    elif isinstance(payload, dict) and isinstance(payload.get('rows'), list):
        raw_rows = payload['rows']
    elif isinstance(payload, dict) and isinstance(payload.get('records'), list):
        raw_rows = payload['records']
    else:
        raise ValueError('更正台账必须包含 csv 内容或 rows 记录数组')

    normalized = normalize_rows(raw_rows)
    old_by_id = {row['part_id']: row for row in dataset.rows}
    new_by_id = {row['part_id']: row for row in normalized}
    changed_variants = set()
    correction_count = 0
    stamp = utc_stamp()

    for part_id, new_row in new_by_id.items():
        old_row = old_by_id.get(part_id)
        if old_row == new_row:
            continue
        variants = {new_row['clip_variant']}
        if old_row is not None:
            variants.add(old_row['clip_variant'])
        changed_variants.update(variants)
        session.add(RecordCorrection(
            dataset_id=dataset.id, part_id=part_id,
            revision=int(dataset.revision or 1) + 1,
            old_row=old_row or {}, new_row=new_row,
            changed_variants=sorted(variants),
            reason=(payload.get('reason') or payload.get('note')),
            actor_id=getattr(actor, 'id', None), created_at=stamp))
        correction_count += 1

    for part_id, old_row in old_by_id.items():
        if part_id not in new_by_id:
            changed_variants.add(old_row['clip_variant'])
            session.add(RecordCorrection(
                dataset_id=dataset.id, part_id=part_id,
                revision=int(dataset.revision or 1) + 1,
                old_row=old_row, new_row={},
                changed_variants=[old_row['clip_variant']],
                reason=(payload.get('reason') or payload.get('note')),
                actor_id=getattr(actor, 'id', None), created_at=stamp))
            correction_count += 1

    dataset.revision = int(dataset.revision or 1) + 1
    dataset.rows = normalized
    dataset.checksum = rows_checksum(normalized)
    if isinstance(payload, dict) and payload.get('name'):
        dataset.name = payload['name']

    stale_run_ids = _mark_stale_runs(session, dataset.id)
    record(session, 'dataset.csv_corrected', dataset.id, getattr(actor, 'id', None))
    session.commit()
    recomputed_run_ids = _auto_recompute(
        session, stale_run_ids, sorted(changed_variants), actor, payload)
    return {
        'id': dataset.id, 'name': dataset.name, 'checksum': dataset.checksum,
        'revision': dataset.revision, 'count': len(dataset.rows),
        'correction_count': correction_count,
        'changed_variants': sorted(changed_variants),
        'stale_run_ids': stale_run_ids,
        'recomputed_run_ids': recomputed_run_ids,
    }


def list_corrections(session, dataset_id=None):
    statement = select(RecordCorrection).order_by(RecordCorrection.id.desc()).limit(200)
    if dataset_id is not None:
        statement = statement.where(RecordCorrection.dataset_id == dataset_id)
    return [correction_info(item) for item in session.scalars(statement)]


correct_reading = correct_record
update_record = correct_record
correct_row = correct_record
