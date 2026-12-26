from __future__ import annotations

import os
from collections.abc import AsyncIterator
from pathlib import Path
from urllib.parse import urlparse

import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend.app.config import settings
from backend.app.db.base import Base
from backend.app.db.checkpoints import CheckpointManager
from backend.app.db.engine import create_async_db_engine, create_session_factory
from backend.app.db.models import WorkCalendar
from backend.scripts.seed_data import seed_database

REPO_ROOT = Path(__file__).resolve().parents[1]

# Runtime tables cleared between seeded tests (preserving static seed & 365-day work_calendar).
_RUNTIME_TABLES: tuple[str, ...] = (
    "call_traces",
    "audit_logs",
    "pending_actions",
    "run_events",
    "run_resumes",
    "runs",
    "threads",
    "drafts",
    "reschedule_requests",
    "meeting_participants",
    "meetings",
    "request_approvals",
    "requests",
    "user_sessions",
    "policy_index_versions",
)

# Backwards-compatible alias used by E2E and eval scripts
_MUTABLE_TABLES: tuple[str, ...] = _RUNTIME_TABLES


def assert_safe_test_db(url: str) -> str:
    """Hard safety guard: tests may ONLY operate on `flowpilot_test*` databases."""
    db_name = urlparse(url).path.lstrip("/")
    if not db_name or not db_name.startswith("flowpilot_test"):
        raise RuntimeError(
            f"Refusing to run test against non-test database {db_name!r}. "
            "Database name MUST start with 'flowpilot_test'."
        )
    return db_name


@pytest.fixture(scope="session", autouse=True)
def _verify_test_database_isolation() -> None:
    assert_safe_test_db(settings.test_mysql_url)
    assert_safe_test_db(settings.test_checkpoint_db_uri)


@pytest.fixture(scope="session")
def migrated_test_db() -> None:
    """Ensure `flowpilot_test` is migrated to Alembic head once per test session."""
    sync_test_url = settings.test_mysql_url.replace("mysql+aiomysql://", "mysql+pymysql://")
    assert_safe_test_db(sync_test_url)

    prev = os.environ.get("ALEMBIC_SYNC_URL")
    os.environ["ALEMBIC_SYNC_URL"] = sync_test_url
    try:
        cfg = Config(str(REPO_ROOT / "backend" / "alembic.ini"))
        command.upgrade(cfg, "head")
    finally:
        if prev is None:
            os.environ.pop("ALEMBIC_SYNC_URL", None)
        else:
            os.environ["ALEMBIC_SYNC_URL"] = prev


@pytest_asyncio.fixture
async def test_engine(migrated_test_db: None) -> AsyncIterator[AsyncEngine]:
    assert_safe_test_db(settings.test_mysql_url)
    engine = create_async_db_engine(
        settings.test_mysql_url,
        pool_size=5,
        max_overflow=5,
        pool_pre_ping=False,
    )
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
def test_session_factory(test_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return create_session_factory(test_engine)


@pytest_asyncio.fixture
async def clean_test_db(test_engine: AsyncEngine) -> AsyncIterator[None]:
    """Full truncate of all ORM tables in `flowpilot_test` (used by seed idempotency test)."""
    assert_safe_test_db(settings.test_mysql_url)
    table_names = [t.name for t in reversed(Base.metadata.sorted_tables)]
    async with test_engine.begin() as conn:
        await conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
        for name in table_names:
            await conn.execute(text(f"TRUNCATE TABLE `{name}`"))
        await conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))
    yield


@pytest_asyncio.fixture
async def seeded_test_db(
    test_engine: AsyncEngine,
    test_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Fast reset of runtime tables + in-place reset of seeded accounts/balances.

    Skips re-running ~50 sequential seed queries when static seed data is already present,
    cutting WAN Cloud MySQL round-trips per test by ~5x.
    """
    assert_safe_test_db(settings.test_mysql_url)
    async with test_engine.begin() as conn:
        await conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
        for name in _RUNTIME_TABLES:
            await conn.execute(text(f"DELETE FROM `{name}`"))
        await conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))

        counts = (
            await conn.execute(
                text(
                    "SELECT "
                    "(SELECT COUNT(*) FROM users), "
                    "(SELECT COUNT(*) FROM leave_balances WHERE year = 2027), "
                    "(SELECT COUNT(*) FROM work_calendar), "
                    "(SELECT COUNT(*) FROM policy_clauses), "
                    "(SELECT COUNT(*) FROM calendar_locks)"
                )
            )
        ).one()
        is_seeded = (
            counts[0] == 5
            and counts[1] == 5
            and counts[2] >= 365
            and counts[3] >= 9
            and counts[4] == 5
        )
        if is_seeded:
            await conn.execute(text("UPDATE users SET is_active = 1"))
            await conn.execute(
                text(
                    "UPDATE departments SET manager_id = CASE id "
                    "WHEN 'D_RD' THEN 'M01' WHEN 'D_SALES' THEN 'M02' "
                    "WHEN 'D_HR' THEN 'H01' ELSE manager_id END"
                )
            )
            await conn.execute(
                text(
                    "UPDATE leave_balances SET used_days = 0, pending_days = 0, version = 1 "
                    "WHERE year = 2027"
                )
            )
            await conn.execute(
                text("DELETE FROM user_roles WHERE NOT (user_id = 'H01' AND role_code = 'hr') "
                     "AND role_code = 'hr'")
            )
            await conn.execute(text("DELETE FROM hr_scopes WHERE user_id != 'H01'"))
            return

    async with test_session_factory() as session:
        cal_count = (await session.execute(select(func.count(WorkCalendar.cal_date)))).scalar_one()
        await seed_database(session, skip_calendar_if_populated=(cal_count >= 365))


@pytest_asyncio.fixture
async def test_checkpoint_manager() -> AsyncIterator[CheckpointManager]:
    assert_safe_test_db(settings.test_checkpoint_db_uri)
    manager = CheckpointManager(use_test_db=True)
    await manager.open(run_setup=True)
    try:
        yield manager
    finally:
        await manager.close()
