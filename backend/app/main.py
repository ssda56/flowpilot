from __future__ import annotations

from fastapi import FastAPI

from backend.app.config import settings


def create_app() -> FastAPI:
    app = FastAPI(
        title="FlowPilot v3.1",
        version="0.1.0",
        description="Intelligent OA Workbench API",
    )

    @app.get("/api/health")
    async def health() -> dict[str, object]:
        return {
            "status": "ok",
            "modes": {
                "llm_provider": settings.llm_provider,
                "agent_mode": settings.agent_mode,
                "travel_mode": settings.travel_mode,
                "langfuse_enabled": settings.langfuse_enabled,
            },
            "components": {
                "mysql": "not_wired",
                "redis": "not_wired",
                "qdrant": "not_wired",
                "bm25": "not_wired",
                "travel_mcp": "not_wired",
                "tracing": "disabled" if not settings.langfuse_enabled else "not_wired",
            },
        }

    return app


app = create_app()
