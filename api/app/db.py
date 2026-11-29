import os

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from sqlalchemy.pool import StaticPool

DATABASE_URL = os.environ.get("DATABASE_URL", "sqlite+pysqlite:///:memory:")

# ponytail: sqlite only for fast local tests; CI runs the same tests on Postgres.
_sqlite = DATABASE_URL.startswith("sqlite")
_kw = {"connect_args": {"check_same_thread": False}, "poolclass": StaticPool} if _sqlite else {}
engine = create_engine(DATABASE_URL, pool_pre_ping=True, **_kw)
SessionLocal = sessionmaker(engine, expire_on_commit=False)

if _sqlite:  # make SQLite enforce foreign keys like Postgres, so tests catch ordering/FK bugs
    from sqlalchemy import event

    @event.listens_for(engine, "connect")
    def _fk_on(dbapi_conn, _):
        dbapi_conn.execute("PRAGMA foreign_keys=ON")


class Base(DeclarativeBase):
    pass


def get_db():
    with SessionLocal() as db:
        yield db
