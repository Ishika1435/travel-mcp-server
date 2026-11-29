"""Engine and session handling. Domain code only flushes; session_scope commits."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from receipts.config import STATEMENT_TIMEOUT_MS, database_url


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    return create_engine(
        database_url(),
        pool_size=5,
        max_overflow=2,
        pool_pre_ping=True,
        # Recycling forces a fresh connection; pre_ping already catches dead ones.
        pool_recycle=3600,
        connect_args={
            "options": f"-c statement_timeout={STATEMENT_TIMEOUT_MS} -c timezone=Asia/Kolkata",
            "connect_timeout": 5,
        },
    )


@lru_cache(maxsize=1)
def _factory() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), expire_on_commit=False)


@contextmanager
def session_scope() -> Iterator[Session]:
    session = _factory()()
    try:
        yield session
        session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()
