import json
import logging
import uuid

from sqlalchemy import select, update

from src.config.database import Session
from src.constants.workflow import RunStatus
from src.domain.project import analyze, changed_basis_variants, merge_reports, reanalyze
from src.models.dataset import Dataset
from src.models.run import Run
from src.services.audit import record


class Job(tuple):
    """Three positional fields for backward compatibility plus execution context."""

    def __new__(cls, run_id, rows, settings, context):
        job = super().__new__(cls, (run_id, rows, settings))
        job.context = context
        return job


def recover_jobs():
    with Session.begin() as session:
        session.execute(update(Run).where(Run.status == RunStatus.RUNNING).values(status=RunStatus.QUEUED))


def claim():
    with Session.begin() as session:
        run = session.scalar(select(Run).where(Run.status == RunStatus.QUEUED)
                             .order_by(Run.id).limit(1).with_for_update(skip_locked=True))
        if run is None:
            return None
        token = str(uuid.uuid4())
        run.status = RunStatus.RUNNING
        run.job_token = token
        dataset = session.get(Dataset, run.dataset_id)
        context = {
            'job_token': token,
            'version': run.version,
            'dataset_revision': run.dataset_revision,
            'scoped_variants': run.scoped_variants,
        }
        record(session, 'run.started', run.id)
        return Job(run.id, dataset.rows, run.settings, context)


def _normalize_job(job):
    context = getattr(job, 'context', None) or {}
    if isinstance(job, dict):
        return (job['run_id'], job['rows'], job.get('settings', {}),
                job.get('context', context))
    if len(job) == 3:
        return job[0], job[1], job[2], context
    return job[0], job[1], job[2], (job[3] or context)


def _load_previous(run_id, token):
    with Session.begin() as session:
        run = session.get(Run, run_id)
        if run is None:
            return None, None
        if token and run.job_token is not None and run.job_token != token:
            return None, None
        return run.result, run.scoped_variants


def execute(job, rows=None, settings=None, context=None):
    if rows is not None:
        job = (job, rows, settings or {}, context or {})
    run_id, rows, settings, context = _normalize_job(job)
    token = context.get('job_token')
    result = None
    error_message = None
    try:
        previous, stored_scope = _load_previous(run_id, token)
        scoped = context.get('scoped_variants', stored_scope)
        if scoped is not None and previous:
            result = reanalyze(rows, settings, changed_variants=scoped, previous_report=previous)
        else:
            result = analyze(rows, settings)
        json.dumps(result, ensure_ascii=False, allow_nan=False)
    except ValueError as error:
        result = None
        error_message = str(error)
    except Exception:
        logging.getLogger(__name__).exception('计算运行 %s 失败', run_id)
        result = None
        error_message = '计算遇到内部错误，请检查台账后重试。'

    with Session.begin() as session:
        run = session.get(Run, run_id)
        if run is None:
            logging.getLogger(__name__).error('计算完成但运行 %s 已不存在', run_id)
            return 'missing'

        current_token = getattr(run, 'job_token', None)
        current_version = int(getattr(run, 'version', 1) or 1)
        version_stale = context.get('version') not in (None, current_version)
        token_stale = bool(token) and current_token is not None and current_token != token
        superseded = version_stale or token_stale

        if error_message is not None:
            if not superseded:
                run.status = RunStatus.FAILED
                run.error = error_message
                run.basis_complete = False
                record(session, 'run.failed', run.id)
            else:
                record(session, 'run.superseded', run.id)
            return RunStatus.FAILED if not superseded else RunStatus.SUPERSEDED

        dataset = session.get(Dataset, run.dataset_id)
        stale_basis = set(changed_basis_variants(dataset.rows, result)) if dataset else set()
        requested_scope = context.get('scoped_variants', getattr(run, 'scoped_variants', None))
        if requested_scope is None:
            safe_scope = sorted(set((result or {}).get('variant_states', {})) - stale_basis)
        else:
            safe_scope = sorted(set(requested_scope) - stale_basis)

        partial = requested_scope is not None
        if partial and run.result:
            # Patch only this job's variants. This lets disjoint corrections merge
            # even when their workers finish out of order.
            if safe_scope:
                run.result = merge_reports(
                    run.result, result, safe_scope, settings=run.settings or settings)
        elif not superseded:
            run.result = result

        if superseded:
            # A newer attempt owns run.status; the safe partial patch above is optional.
            if dataset is not None and run.result is not None:
                run.stale = bool(changed_basis_variants(dataset.rows, run.result))
            record(session, 'run.superseded', run.id)
            return RunStatus.SUPERSEDED

        run.status = RunStatus.COMPLETED
        run.error = None
        run.basis_complete = bool(result.get('basis_complete', True))
        current_stale = changed_basis_variants(dataset.rows, run.result) if dataset else []
        run.stale = bool(current_stale)
        record(session, 'run.completed', run.id)
        return RunStatus.COMPLETED
