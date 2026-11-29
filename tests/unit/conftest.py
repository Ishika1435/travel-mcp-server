"""Fixtures for unit tests against a real, disposable Postgres (D15).

The `engine` fixture wipes the public schema of the database in DATABASE_URL, so CI
points it at a throwaway service container. Never point it at the deployed database.
Tests that don't touch Postgres run anywhere.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import datetime

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session

from receipts.config import IST

# A fixed "now" so date rules don't depend on when CI runs.
NOW = datetime(2026, 11, 30, 10, 0, tzinfo=IST)


@pytest.fixture
def now() -> datetime:
    return NOW


@pytest.fixture(scope="session")
def engine() -> Iterator[Engine]:
    if not os.environ.get("DATABASE_URL"):
        pytest.skip("DATABASE_URL not set; Postgres tests run in CI")
    from receipts.config import database_url

    url = database_url()
    if "onrender.com" in url or "render.com" in url:
        pytest.exit("Refusing to run destructive tests against a Render database")
    eng = create_engine(url, connect_args={"options": "-c timezone=Asia/Kolkata"})
    with eng.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    yield eng
    eng.dispose()


@pytest.fixture(scope="session")
def migrated(engine: Engine) -> Engine:
    from receipts.migrate import upgrade_head

    with engine.begin() as conn:
        upgrade_head(conn)
    return engine


@pytest.fixture(scope="session")
def seeded(migrated: Engine) -> Engine:
    from receipts.seed import seed_if_needed

    with Session(migrated) as s:
        seed_if_needed(s)
        s.commit()
    return migrated


@pytest.fixture
def db(seeded: Engine) -> Iterator[Session]:
    """A session whose work is rolled back after each test."""
    conn = seeded.connect()
    trans = conn.begin()
    session = Session(bind=conn, join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        session.close()
        trans.rollback()
        conn.close()
