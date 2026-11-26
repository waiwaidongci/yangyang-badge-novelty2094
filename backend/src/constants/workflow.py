from enum import StrEnum


class Role(StrEnum):
    ADMIN = 'admin'
    ANALYST = 'analyst'
    VIEWER = 'viewer'


class RunStatus(StrEnum):
    QUEUED = 'queued'
    RUNNING = 'running'
    COMPLETED = 'completed'
    FAILED = 'failed'
    STALE = 'stale'
    SUPERSEDED = 'superseded'


class Decision(StrEnum):
    APPROVED = 'approved'
    REJECTED = 'rejected'
