from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from backend.app.config import settings
from backend.app.services.health import collect_health_report

router = APIRouter(prefix="/api", tags=["health"])


@router.get("/health")
async def health(request: Request) -> dict[str, Any]:
    return await collect_health_report(
        db_engine=getattr(request.app.state, "db_engine", None),
        checkpoint_manager=getattr(request.app.state, "checkpoint_manager", None),
        session_factory=getattr(request.app.state, "session_factory", None),
        travel_mcp_gateway=getattr(request.app.state, "travel_mcp_gateway", None),
        tracing_exporter=getattr(request.app.state, "tracing_exporter", None),
        app_settings=getattr(request.app.state, "settings", settings),
    )
