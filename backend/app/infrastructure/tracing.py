from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from backend.app.config import Settings, settings

_SENSITIVE_KEYS: frozenset[str] = frozenset(
    {
        "password",
        "password_hash",
        "api_key",
        "secret",
        "secret_key",
        "public_key",
        "token",
        "csrf_token",
        "cookie",
        "set-cookie",
        "authorization",
        "fp_session",
        "mysql_url",
        "checkpoint_db_uri",
    }
)
_URI_SECRET_RE = re.compile(r"(mysql(?:\+\w+)?|redis|https?)://[^/\s:@]+:[^/\s@]+@", re.IGNORECASE)


def sanitize_trace_payload(value: Any) -> Any:
    """Recursively strip/redact sensitive keys and credential-bearing URIs."""
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for k, v in value.items():
            key_lower = str(k).lower()
            if key_lower in _SENSITIVE_KEYS or any(
                s in key_lower for s in ("password", "secret", "api_key", "token", "cookie")
            ):
                cleaned[str(k)] = "[REDACTED]"
            else:
                cleaned[str(k)] = sanitize_trace_payload(v)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [sanitize_trace_payload(item) for item in value]
    if isinstance(value, str):
        return _URI_SECRET_RE.sub(r"\1://[REDACTED]@", value)
    return value


@dataclass(frozen=True)
class TraceEvent:
    run_id: str
    name: str
    payload: dict[str, Any]


ExporterFn = Callable[[TraceEvent], Awaitable[None]]


class TracingExporter:
    """Bounded async sanitized Langfuse trace exporter.

    - Disabled by default (`LANGFUSE_ENABLED=false`).
    - Never blocks business transactions; sets `degraded=True` when queue overflows or export fails.
    """

    def __init__(
        self,
        *,
        app_settings: Settings = settings,
        enabled: bool | None = None,
        max_queue_size: int = 100,
        exporter_fn: ExporterFn | None = None,
    ) -> None:
        self._settings = app_settings
        self._enabled = app_settings.langfuse_enabled if enabled is None else enabled
        self._queue: asyncio.Queue[TraceEvent] = asyncio.Queue(maxsize=max_queue_size)
        self._exporter_fn = exporter_fn
        self._worker_task: asyncio.Task[None] | None = None
        self._degraded: bool = False
        self._exported_count: int = 0

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def degraded(self) -> bool:
        return self._degraded

    @property
    def exported_count(self) -> int:
        return self._exported_count

    def health_status(self) -> str:
        if not self._enabled:
            return "disabled"
        return "degraded" if self._degraded else "ok"

    async def start(self) -> None:
        if not self._enabled or self._worker_task is not None:
            return
        self._worker_task = asyncio.create_task(self._worker_loop())

    async def stop(self) -> None:
        if self._worker_task is not None:
            self._worker_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._worker_task
            self._worker_task = None

    async def _default_export(self, event: TraceEvent) -> None:
        if (
            not self._settings.langfuse_base_url
            or not self._settings.langfuse_public_key
            or not self._settings.langfuse_secret_key
        ):
            raise RuntimeError("Langfuse credentials incomplete")
        # Non-blocking Langfuse SDK dispatch when configured in live env
        from langfuse import Langfuse

        client = Langfuse(
            host=self._settings.langfuse_base_url,
            public_key=self._settings.langfuse_public_key,
            secret_key=self._settings.langfuse_secret_key,
        )
        client.create_event(name=event.name, metadata=event.payload)
        client.flush()

    async def _worker_loop(self) -> None:
        while True:
            event = await self._queue.get()
            try:
                if self._exporter_fn is not None:
                    await self._exporter_fn(event)
                else:
                    await asyncio.to_thread(asyncio.run, self._default_export(event))
                self._exported_count += 1
            except Exception:  # noqa: BLE001
                self._degraded = True
            finally:
                self._queue.task_done()

    def enqueue(self, run_id: str, name: str, payload: dict[str, Any]) -> bool:
        """Non-blocking sanitized enqueue. Returns True if queued, False if disabled/degraded."""
        if not self._enabled:
            return False
        sanitized = sanitize_trace_payload(payload)
        try:
            self._queue.put_nowait(TraceEvent(run_id=run_id, name=name, payload=sanitized))
            return True
        except asyncio.QueueFull:
            self._degraded = True
            return False

    async def flush(self, timeout: float = 1.0) -> None:
        if not self._enabled:
            return
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._queue.join(), timeout=timeout)
