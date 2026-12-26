from __future__ import annotations

import asyncio
import os
import sys
import uuid
from contextlib import AsyncExitStack
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.types import Tool

from backend.app.config import Settings, settings
from backend.app.infrastructure.cache import TravelCacheService
from backend.app.infrastructure.rate_limit import RateLimiter

REPO_ROOT = Path(__file__).resolve().parents[3]
EXPECTED_TRAVEL_TOOLS: frozenset[str] = frozenset(
    {"search_places", "plan_route", "get_weather"}
)
VALID_ADAPTER_STATUSES: frozenset[str] = frozenset(
    {"SUCCESS", "PARTIAL", "RETRYABLE_ERROR", "NON_RETRYABLE_ERROR"}
)
MAX_RECONNECTS = 1


class MCPContractError(RuntimeError):
    """Raised when Travel MCP Server violates tool whitelist or outputSchema contract."""


@dataclass(frozen=True)
class MCPCallResult:
    request_id: str
    generation: int
    tool_name: str
    status: str
    payload: dict[str, Any]
    cache_hit: bool = False
    cache_degraded: bool = False
    rate_limit_degraded: bool = False
    reconnected: bool = False


def validate_tool_schemas(tools: list[Tool]) -> dict[str, Tool]:
    """Strictly validate tools/list against whitelist and require outputSchema on every tool."""
    registered: dict[str, Tool] = {}
    for tool in tools:
        if tool.name not in EXPECTED_TRAVEL_TOOLS:
            raise MCPContractError(
                f"Refusing to register unapproved MCP tool {tool.name!r}. "
                f"Allowed: {sorted(EXPECTED_TRAVEL_TOOLS)}"
            )
        if tool.output_schema is None:
            raise MCPContractError(f"MCP tool {tool.name!r} is missing required outputSchema")
        registered[tool.name] = tool

    missing = EXPECTED_TRAVEL_TOOLS - set(registered.keys())
    if missing:
        raise MCPContractError(f"Travel MCP Server missing required tools: {sorted(missing)}")
    return registered


class TravelMCPGateway:
    """Backend stdio MCP client gateway with schema validation, generation tracking, and reconnect."""

    def __init__(
        self,
        *,
        app_settings: Settings = settings,
        mode: str | None = None,
        cache: TravelCacheService | None = None,
        rate_limiter: RateLimiter | None = None,
        server_args: list[str] | None = None,
        call_timeout_seconds: float = 10.0,
    ) -> None:
        self._settings = app_settings
        self._mode = (mode or app_settings.travel_mode).strip().lower()
        self._cache = cache
        self._rate_limiter = rate_limiter
        self._server_args = server_args or ["-m", "travel_mcp.server"]
        self._call_timeout = call_timeout_seconds

        self._stack: AsyncExitStack | None = None
        self._session: ClientSession | None = None
        self._generation: int = 0
        self._registered_tools: dict[str, Tool] = {}
        self._lock = asyncio.Lock()

    @property
    def generation(self) -> int:
        return self._generation

    @property
    def registered_tools(self) -> dict[str, Tool]:
        return dict(self._registered_tools)

    @property
    def mode(self) -> str:
        return self._mode

    def _build_server_params(self) -> StdioServerParameters:
        env = dict(os.environ)
        env["TRAVEL_MODE"] = self._mode
        env["AMAP_API_KEY"] = self._settings.amap_api_key
        env["OPENWEATHER_API_KEY"] = self._settings.openweather_api_key
        src_path = str(REPO_ROOT / "travel_mcp" / "src")
        existing_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{src_path}{os.pathsep}{existing_pp}" if existing_pp else src_path
        return StdioServerParameters(
            command=sys.executable,
            args=list(self._server_args),
            env=env,
            cwd=str(REPO_ROOT),
        )

    async def connect(self) -> dict[str, Tool]:
        async with self._lock:
            return await self._connect_locked()

    async def _connect_locked(self) -> dict[str, Tool]:
        await self._close_locked()
        stack = AsyncExitStack()
        try:
            params = self._build_server_params()
            read_stream, write_stream = await stack.enter_async_context(stdio_client(params))
            session = await stack.enter_async_context(ClientSession(read_stream, write_stream))
            await asyncio.wait_for(session.initialize(), timeout=self._call_timeout)
            tools_res = await asyncio.wait_for(session.list_tools(), timeout=self._call_timeout)
            registered = validate_tool_schemas(list(tools_res.tools))
        except Exception:
            await stack.aclose()
            raise

        self._stack = stack
        self._session = session
        self._registered_tools = registered
        self._generation += 1
        return dict(registered)

    async def _close_locked(self) -> None:
        self._session = None
        if self._stack is not None:
            try:
                await self._stack.aclose()
            except Exception:  # noqa: BLE001, S110
                pass
            self._stack = None

    async def close(self) -> None:
        async with self._lock:
            self._generation += 1
            await self._close_locked()

    async def force_drop_connection(self) -> None:
        """Test/fault-injection helper: drop active stdio session and bump generation."""
        async with self._lock:
            self._generation += 1
            await self._close_locked()

    async def health_check(self) -> tuple[bool, str]:
        try:
            if self._session is None:
                await self.connect()
            assert self._session is not None
            tools_res = await asyncio.wait_for(self._session.list_tools(), timeout=3.0)
            validate_tool_schemas(list(tools_res.tools))
            return True, "ok"
        except Exception:  # noqa: BLE001
            return False, "unavailable"

    async def call_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        user_task_scope: str = "system",
        valid_until: datetime | None = None,
        rate_limit_max: int = 30,
        rate_limit_window_seconds: int = 60,
    ) -> MCPCallResult:
        if tool_name not in EXPECTED_TRAVEL_TOOLS:
            raise MCPContractError(f"Tool {tool_name!r} is not in Travel MCP whitelist")

        request_id = f"mcp-{uuid.uuid4().hex[:12]}"
        rl_degraded = False
        if self._rate_limiter is not None:
            decision = await self._rate_limiter.enforce(
                f"travel_mcp:{user_task_scope}:{tool_name}",
                limit=rate_limit_max,
                window_seconds=rate_limit_window_seconds,
            )
            rl_degraded = decision.degraded

        cache_degraded = False
        if self._cache is not None:
            lookup = await self._cache.get(
                mode=self._mode,
                tool=tool_name,
                user_task_scope=user_task_scope,
                params=arguments,
            )
            cache_degraded = lookup.degraded
            if lookup.hit and lookup.payload is not None:
                return MCPCallResult(
                    request_id=request_id,
                    generation=self._generation,
                    tool_name=tool_name,
                    status="SUCCESS",
                    payload=lookup.payload,
                    cache_hit=True,
                    cache_degraded=cache_degraded,
                    rate_limit_degraded=rl_degraded,
                )

        reconnected = False
        last_error_msg = "MCP transport failure"

        for attempt in range(MAX_RECONNECTS + 1):
            async with self._lock:
                if self._session is None:
                    await self._connect_locked()
                session = self._session
                call_gen = self._generation

            assert session is not None
            try:
                raw_res = await asyncio.wait_for(
                    session.call_tool(tool_name, arguments),
                    timeout=self._call_timeout,
                )
            except Exception as exc:  # noqa: BLE001
                last_error_msg = f"{type(exc).__name__}"
                if attempt < MAX_RECONNECTS:
                    async with self._lock:
                        await self._connect_locked()
                    reconnected = True
                    continue
                return MCPCallResult(
                    request_id=request_id,
                    generation=self._generation,
                    tool_name=tool_name,
                    status="RETRYABLE_ERROR",
                    payload={
                        "status": "RETRYABLE_ERROR",
                        "provider": "travel_mcp",
                        "message": f"MCP transport error after reconnect: {last_error_msg}",
                    },
                    cache_hit=False,
                    cache_degraded=cache_degraded,
                    rate_limit_degraded=rl_degraded,
                    reconnected=reconnected,
                )

            # Discard late response if connection generation changed while awaiting
            if call_gen != self._generation:
                if attempt < MAX_RECONNECTS:
                    reconnected = True
                    continue
                return MCPCallResult(
                    request_id=request_id,
                    generation=self._generation,
                    tool_name=tool_name,
                    status="RETRYABLE_ERROR",
                    payload={
                        "status": "RETRYABLE_ERROR",
                        "provider": "travel_mcp",
                        "message": "Discarded stale response from superseded MCP generation",
                    },
                    reconnected=reconnected,
                )

            payload = dict(raw_res.structured_content or {})
            adapter_status = str(payload.get("status", "NON_RETRYABLE_ERROR"))
            if adapter_status not in VALID_ADAPTER_STATUSES:
                adapter_status = "NON_RETRYABLE_ERROR"
                payload["status"] = adapter_status

            if self._cache is not None and adapter_status == "SUCCESS":
                _, set_degraded = await self._cache.set_if_success(
                    mode=self._mode,
                    tool=tool_name,
                    user_task_scope=user_task_scope,
                    params=arguments,
                    payload=payload,
                    valid_until=valid_until,
                )
                cache_degraded = cache_degraded or set_degraded

            return MCPCallResult(
                request_id=request_id,
                generation=call_gen,
                tool_name=tool_name,
                status=adapter_status,
                payload=payload,
                cache_hit=False,
                cache_degraded=cache_degraded,
                rate_limit_degraded=rl_degraded,
                reconnected=reconnected,
            )

        return MCPCallResult(
            request_id=request_id,
            generation=self._generation,
            tool_name=tool_name,
            status="RETRYABLE_ERROR",
            payload={"status": "RETRYABLE_ERROR", "message": last_error_msg},
            reconnected=reconnected,
        )
