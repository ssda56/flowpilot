from __future__ import annotations

from urllib.parse import urlparse

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from backend.app.config import Settings, settings


def assert_flowpilot_db(url: str) -> str:
    """Hard safety guard: only `flowpilot*` databases are allowed on Cloud MySQL."""
    db_name = urlparse(url).path.lstrip("/")
    if not db_name or not db_name.startswith("flowpilot"):
        raise RuntimeError(
            f"Refusing to connect to non-flowpilot database {db_name!r}. "
            "Database name MUST start with 'flowpilot'."
        )
    return db_name


def create_async_db_engine(
    url: str | None = None,
    *,
    app_settings: Settings = settings,
    pool_size: int | None = None,
    max_overflow: int | None = None,
    pool_recycle: int | None = None,
) -> AsyncEngine:
    target_url = url or app_settings.mysql_url
    assert_flowpilot_db(target_url)

    engine = create_async_engine(
        target_url,
        isolation_level="READ COMMITTED",
        pool_size=pool_size if pool_size is not None else app_settings.mysql_pool_size,
        max_overflow=max_overflow if max_overflow is not None else app_settings.mysql_max_overflow,
        pool_pre_ping=True,
        pool_recycle=pool_recycle if pool_recycle is not None else app_settings.mysql_pool_recycle,
        connect_args={
            "init_command": "SET time_zone = '+00:00'",
        },
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _set_utc_timezone(dbapi_connection: object, _connection_record: object) -> None:
        cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
        try:
            cursor.execute("SET time_zone = '+00:00'")
        finally:
            cursor.close()

    return engine


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )


async def ping_database(engine: AsyncEngine) -> tuple[bool, str]:
    """Verify DB connectivity and UTC session timezone without exposing credentials/host."""
    async with engine.connect() as conn:
        result = await conn.execute(text("SELECT 1, @@session.time_zone"))
        row = result.one()
        if row[0] != 1:
            return False, "unexpected_probe_result"
        if row[1] != "+00:00":
            return False, "invalid_session_timezone"
        return True, "ok"
