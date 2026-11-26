from sqlalchemy import inspect, text

from src.config.database import Base, engine
from src.models import account, audit, correction, dataset, review, run  # noqa: F401

_COLUMN_PATCHES = {
    'datasets': {
        'revision': 'INTEGER NOT NULL DEFAULT 1',
    },
    'analysis_runs': {
        'root_id': 'INTEGER',
        'parent_id': 'INTEGER',
        'version': 'INTEGER NOT NULL DEFAULT 1',
        'dataset_revision': 'INTEGER NOT NULL DEFAULT 1',
        'basis_checksum': 'VARCHAR(64)',
        'scoped_variants': 'JSON',
        'job_token': 'VARCHAR(64)',
        'basis_complete': 'BOOLEAN NOT NULL DEFAULT TRUE',
        'stale': 'BOOLEAN NOT NULL DEFAULT FALSE',
    },
    'reviews': {
        'version': 'INTEGER NOT NULL DEFAULT 1',
        'snapshot': 'JSON',
        'artifacts': 'JSON',
    },
}


def ensure_columns():
    """Add columns introduced after the first snapshot without requiring a CLI migration."""
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    for table, patches in _COLUMN_PATCHES.items():
        if table not in tables:
            continue
        present = {column['name'] for column in inspector.get_columns(table)}
        for name, declaration in patches.items():
            if name in present:
                continue
            with engine.begin() as connection:
                connection.execute(text(f'ALTER TABLE {table} ADD COLUMN {name} {declaration}'))


def bootstrap():
    Base.metadata.create_all(engine)
    ensure_columns()
