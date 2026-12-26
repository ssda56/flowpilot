from __future__ import annotations

from typing import Any, Self

import aiomysql
from langgraph.checkpoint.mysql.aio import AIOMySQLSaver

from backend.app.config import Settings, settings
from backend.app.db.engine import assert_flowpilot_db


def _patch_aiomysql_escape_bytes() -> None:
    """Compatibility shim for aiomysql==0.3.2 with pymysql>=2.2.

    pymysql>=2.2 replaced `escape_bytes_prefixed` with a non-callable sentinel string,
    causing `aiomysql.connection.Connection.escape(bytes)` to raise TypeError when
    binding binary checkpoint blobs.
    """
    import aiomysql.connection as aiomysql_conn
    from pymysql.converters import escape_bytes

    if not callable(getattr(aiomysql_conn, "escape_bytes_prefixed", None)):
        aiomysql_conn.escape_bytes_prefixed = escape_bytes


_patch_aiomysql_escape_bytes()


class CheckpointManager:
    """Manages the dedicated aiomysql pool and LangGraph AIOMySQLSaver.

    Uses `settings.get_checkpoint_pool_kwargs()` to safely unquote URL-encoded
    passwords (workaround for langgraph-checkpoint-mysql==3.0.0).
    """

    def __init__(
        self,
        *,
        app_settings: Settings = settings,
        use_test_db: bool = False,
        connect_timeout: float = 10.0,
    ) -> None:
        self._settings = app_settings
        self._use_test_db = use_test_db
        self._connect_timeout = connect_timeout
        self._pool: aiomysql.Pool | None = None
        self._saver: AIOMySQLSaver | None = None

    @property
    def pool(self) -> aiomysql.Pool:
        if self._pool is None:
            raise RuntimeError("CheckpointManager is not opened. Call await open() first.")
        return self._pool

    @property
    def saver(self) -> AIOMySQLSaver:
        if self._saver is None:
            raise RuntimeError("CheckpointManager is not opened. Call await open() first.")
        return self._saver

    async def open(self, *, run_setup: bool = True) -> AIOMySQLSaver:
        _patch_aiomysql_escape_bytes()
        uri = (
            self._settings.test_checkpoint_db_uri
            if self._use_test_db
            else self._settings.checkpoint_db_uri
        )
        assert_flowpilot_db(uri)
        if self._use_test_db:
            db_name = self._settings.get_checkpoint_pool_kwargs(use_test_db=True)["db"]
            if not db_name.startswith("flowpilot_test"):
                raise RuntimeError(
                    f"Refusing to open test checkpoint pool against non-test DB {db_name!r}"
                )

        pool_kwargs: dict[str, Any] = self._settings.get_checkpoint_pool_kwargs(
            use_test_db=self._use_test_db
        )
        pool_kwargs["connect_timeout"] = self._connect_timeout
        self._pool = await aiomysql.create_pool(**pool_kwargs)
        self._saver = AIOMySQLSaver(conn=self._pool)
        if run_setup:
            await self._saver.setup()
        return self._saver

    async def health_check(self) -> tuple[bool, str]:
        if self._pool is None:
            return False, "not_initialized"
        async with self._pool.acquire() as conn, conn.cursor() as cur:
            await cur.execute("SELECT 1, @@autocommit, @@session.time_zone")
            row = await cur.fetchone()
            if not row or row[0] != 1:
                return False, "unexpected_probe_result"
            if row[1] != 1:
                return False, "autocommit_disabled"
            if row[2] != "+00:00":
                return False, "invalid_session_timezone"
            return True, "ok"

    async def close(self) -> None:
        if self._pool is not None:
            self._pool.close()
            await self._pool.wait_closed()
            self._pool = None
            self._saver = None

    async def __aenter__(self) -> Self:
        await self.open(run_setup=True)
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.close()
