from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .settings import DATABASE_URL


class Base(DeclarativeBase):
    pass


if DATABASE_URL.startswith('sqlite'):
    in_memory = ':memory:' in DATABASE_URL or DATABASE_URL.endswith('://')
    engine = create_engine(
        DATABASE_URL,
        pool_pre_ping=True,
        connect_args={'check_same_thread': False},
        **({'poolclass': StaticPool} if in_memory else {}),
    )
else:
    engine = create_engine(DATABASE_URL, pool_pre_ping=True)
Session = sessionmaker(bind=engine, expire_on_commit=False)


def session_scope():
    with Session() as session:
        yield session
