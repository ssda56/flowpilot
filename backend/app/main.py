from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from backend.app.api.auth import router as auth_router
from backend.app.api.chat import router as chat_router
from backend.app.api.health import router as health_router
from backend.app.api.oa import router as oa_router
from backend.app.config import Settings, settings
from backend.app.db.checkpoints import CheckpointManager
from backend.app.db.engine import create_async_db_engine, create_session_factory
from backend.app.infrastructure.clock import Clock, default_clock
from backend.app.infrastructure.tracing import TracingExporter
from backend.app.integrations.model_gateway import ModelGateway
from backend.app.integrations.travel_mcp_client import TravelMCPGateway
from backend.app.retrieval.hybrid_rag import HybridPolicyRetriever


def create_app(
    *,
    app_settings: Settings = settings,
    db_engine: AsyncEngine | None = None,
    checkpoint_manager: CheckpointManager | None = None,
    travel_mcp_gateway: TravelMCPGateway | None = None,
    model_gateway: ModelGateway | None = None,
    policy_retriever: HybridPolicyRetriever | None = None,
    tracing_exporter: TracingExporter | None = None,
    clock: Clock = default_clock,
    use_test_db: bool = False,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        owns_engine = db_engine is None
        owns_cp = checkpoint_manager is None
        owns_mcp = travel_mcp_gateway is None
        owns_tracing = tracing_exporter is None

        engine = db_engine or create_async_db_engine(
            app_settings.test_mysql_url if use_test_db else app_settings.mysql_url,
            app_settings=app_settings,
        )
        cp_mgr = checkpoint_manager or CheckpointManager(
            app_settings=app_settings,
            use_test_db=use_test_db,
        )
        if owns_cp:
            await cp_mgr.open(run_setup=True)

        mcp_gw = travel_mcp_gateway or TravelMCPGateway(app_settings=app_settings)
        tracer = tracing_exporter or TracingExporter(app_settings=app_settings)
        await tracer.start()

        app.state.settings = app_settings
        app.state.clock = clock
        app.state.db_engine = engine
        app.state.session_factory = create_session_factory(engine)
        app.state.checkpoint_manager = cp_mgr
        app.state.travel_mcp_gateway = mcp_gw
        app.state.model_gateway = model_gateway or ModelGateway(app_settings=app_settings)
        app.state.policy_retriever = policy_retriever
        app.state.tracing_exporter = tracer
        app.state.run_tasks = {}
        try:
            yield
        finally:
            for task in list(app.state.run_tasks.values()):
                task.cancel()
            if owns_tracing:
                await tracer.stop()
            if owns_mcp:
                await mcp_gw.close()
            if owns_cp:
                await cp_mgr.close()
            if owns_engine:
                await engine.dispose()

    app = FastAPI(
        title="FlowPilot v3.1",
        version="0.1.0",
        description="Intelligent OA Workbench API",
        lifespan=lifespan,
    )
    app.state.settings = app_settings
    app.state.clock = clock
    if db_engine is not None:
        app.state.db_engine = db_engine
        app.state.session_factory = create_session_factory(db_engine)
    if checkpoint_manager is not None:
        app.state.checkpoint_manager = checkpoint_manager
    if travel_mcp_gateway is not None:
        app.state.travel_mcp_gateway = travel_mcp_gateway
    if model_gateway is not None:
        app.state.model_gateway = model_gateway
    if policy_retriever is not None:
        app.state.policy_retriever = policy_retriever
    if tracing_exporter is not None:
        app.state.tracing_exporter = tracing_exporter
    app.state.run_tasks = {}

    app.include_router(health_router)
    app.include_router(auth_router)
    app.include_router(oa_router)
    app.include_router(chat_router)
    return app


app = create_app()
