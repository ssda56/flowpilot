from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import redis.asyncio as aioredis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend.app.config import Settings, settings
from backend.app.db.checkpoints import CheckpointManager
from backend.app.db.engine import ping_database
from backend.app.db.models import PolicyIndexVersion
from backend.app.infrastructure.tracing import TracingExporter
from backend.app.integrations.travel_mcp_client import TravelMCPGateway


async def _probe_mysql(engine: AsyncEngine | None) -> str:
    if engine is None:
        return "not_wired"
    try:
        ok, _ = await asyncio.wait_for(ping_database(engine), timeout=3.0)
        return "ok" if ok else "unavailable"
    except Exception:  # noqa: BLE001
        return "unavailable"


async def _probe_checkpoints(manager: CheckpointManager | None) -> str:
    if manager is None:
        return "not_wired"
    try:
        ok, _ = await asyncio.wait_for(manager.health_check(), timeout=3.0)
        return "ok" if ok else "unavailable"
    except Exception:  # noqa: BLE001
        return "unavailable"


async def _probe_redis(redis_url: str) -> str:
    client = aioredis.from_url(
        redis_url,
        socket_connect_timeout=1.5,
        socket_timeout=1.5,
    )
    try:
        pong = await asyncio.wait_for(client.ping(), timeout=2.0)
        return "ok" if pong else "unavailable"
    except Exception:  # noqa: BLE001
        return "unavailable"
    finally:
        await client.aclose()


async def _probe_qdrant(qdrant_url: str) -> str:
    base = qdrant_url.rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=1.5) as client:
            resp = await client.get(f"{base}/healthz")
            return "ok" if resp.status_code == 200 else "unavailable"
    except Exception:  # noqa: BLE001
        return "unavailable"


async def _probe_bm25(
    session_factory: async_sessionmaker[AsyncSession] | None,
) -> str:
    if session_factory is None:
        return "not_wired"
    try:
        async with session_factory() as session:
            active = (
                await session.execute(
                    select(PolicyIndexVersion)
                    .where(
                        PolicyIndexVersion.is_active.is_(True),
                        PolicyIndexVersion.status == "active",
                    )
                    .limit(1)
                )
            ).scalar_one_or_none()
        if active is None:
            return "not_published"
        return "ok" if Path(active.bm25_snapshot_path).exists() else "unavailable"
    except Exception:  # noqa: BLE001
        return "unavailable"


async def _probe_travel_mcp(gateway: TravelMCPGateway | None) -> str:
    if gateway is None:
        return "not_wired"
    try:
        ok, _ = await asyncio.wait_for(gateway.health_check(), timeout=4.0)
        return "ok" if ok else "unavailable"
    except Exception:  # noqa: BLE001
        return "unavailable"


async def collect_health_report(
    *,
    db_engine: AsyncEngine | None,
    checkpoint_manager: CheckpointManager | None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    travel_mcp_gateway: TravelMCPGateway | None = None,
    tracing_exporter: TracingExporter | None = None,
    app_settings: Settings = settings,
) -> dict[str, Any]:
    """Probe all runtime components without leaking credentials, hostnames, or URIs."""
    (
        mysql_status,
        cp_status,
        redis_status,
        qdrant_status,
        bm25_status,
        mcp_status,
    ) = await asyncio.gather(
        _probe_mysql(db_engine),
        _probe_checkpoints(checkpoint_manager),
        _probe_redis(app_settings.redis_url),
        _probe_qdrant(app_settings.qdrant_url),
        _probe_bm25(session_factory),
        _probe_travel_mcp(travel_mcp_gateway),
    )

    tracing_status = (
        tracing_exporter.health_status()
        if tracing_exporter is not None
        else ("disabled" if not app_settings.langfuse_enabled else "not_wired")
    )

    components = {
        "mysql": mysql_status,
        "checkpoints": cp_status,
        "redis": redis_status,
        "qdrant": qdrant_status,
        "bm25": bm25_status,
        "travel_mcp": mcp_status,
        "tracing": tracing_status,
    }

    if mysql_status != "ok" or cp_status != "ok":
        overall = "unhealthy"
    elif (
        redis_status != "ok"
        or qdrant_status != "ok"
        or bm25_status == "unavailable"
        or mcp_status == "unavailable"
    ):
        overall = "degraded"
    else:
        overall = "ok"

    return {
        "status": overall,
        "modes": {
            "llm_provider": app_settings.llm_provider,
            "agent_mode": app_settings.agent_mode,
            "travel_mode": app_settings.travel_mode,
            "langfuse_enabled": app_settings.langfuse_enabled,
        },
        "components": components,
    }
