from __future__ import annotations

from datetime import date
from pathlib import Path

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend.app.config import settings
from backend.app.db.checkpoints import CheckpointManager
from backend.app.db.models import PolicyIndexVersion
from backend.app.integrations.travel_mcp_client import TravelMCPGateway
from backend.app.main import create_app
from backend.app.retrieval.embeddings import EXPECTED_EMBEDDING_DIM, get_local_embedder
from backend.app.retrieval.hybrid_rag import HybridPolicyRetriever, rrf_fuse
from backend.app.retrieval.qdrant_store import QdrantPolicyStore
from backend.scripts.policy_index import build_and_publish_index, rollback_index


def test_rrf_formula_and_local_embedder_dim_512() -> None:
    fused = rrf_fuse(
        [
            [("A", 10.0), ("B", 5.0)],
            [("B", 0.9), ("C", 0.8)],
        ],
        k=60,
    )
    scores = dict(fused)
    assert abs(scores["B"] - (1 / 62 + 1 / 61)) < 1e-9
    assert fused[0][0] == "B"

    embedder = get_local_embedder(settings.embedding_model)
    assert embedder.dim == EXPECTED_EMBEDDING_DIM
    vec = embedder.embed_query("差旅住宿与补贴标准")
    assert len(vec) == 512


async def test_hybrid_rag_publish_rollback_visibility_reflection_and_degradation_t38_t45(
    seeded_test_db: None,
    test_engine: AsyncEngine,
    test_session_factory: async_sessionmaker[AsyncSession],
    test_checkpoint_manager: CheckpointManager,
    tmp_path: Path,
) -> None:
    embedder = get_local_embedder(settings.embedding_model)
    created_collections: list[str] = []
    qdrant_store = QdrantPolicyStore(settings.qdrant_url)

    try:
        # 1. Atomic publish v1 and v2, then rollback to v1
        async with test_session_factory() as session:
            v1 = await build_and_publish_index(
                session,
                qdrant_url=settings.qdrant_url,
                embedder=embedder,
                snapshot_dir=tmp_path,
                collection_prefix="fp_test_policy_",
            )
            created_collections.append(v1.qdrant_collection)
            assert v1.is_active is True
            assert v1.status == "active"
            assert v1.clause_count == 9

            v2 = await build_and_publish_index(
                session,
                qdrant_url=settings.qdrant_url,
                embedder=embedder,
                snapshot_dir=tmp_path,
                collection_prefix="fp_test_policy_",
            )
            created_collections.append(v2.qdrant_collection)
            assert v2.is_active is True

            # Verify v1 was atomically archived
            v1_db = (
                await session.execute(
                    select(PolicyIndexVersion).where(PolicyIndexVersion.id == v1.id)
                )
            ).scalar_one()
            assert v1_db.is_active is False
            assert v1_db.status == "archived"

            # Rollback to v1
            rb = await rollback_index(session, target_version_id=v1.id)
            assert rb.id == v1.id
            assert rb.is_active is True

        # 2. Hybrid retrieval: Top 5 -> MySQL re-check -> max 3 evidences + visibility filtering
        retriever = HybridPolicyRetriever(qdrant_store=qdrant_store, embedder=embedder)
        async with test_session_factory() as session:
            # Employee cannot see HR-only clause CL-LEAVE-04
            emp_res = await retriever.retrieve(
                session,
                "连续5个工作日年假工作交接HR复核指引",
                user_roles={"employee"},
                ref_date=date(2027, 3, 10),
                enable_reflection=True,
            )
            assert len(emp_res.evidences) <= 3
            assert all(e.clause_id != "CL-LEAVE-04" for e in emp_res.evidences)
            assert emp_res.degraded_paths == ()

            # HR CAN see CL-LEAVE-04
            hr_res = await retriever.retrieve(
                session,
                "连续5个工作日年假工作交接HR复核指引",
                user_roles={"hr"},
                ref_date=date(2027, 3, 10),
                enable_reflection=True,
            )
            assert any(e.clause_id == "CL-LEAVE-04" for e in hr_res.evidences)

            # Out-of-date query (2028-01-01) filtered out by MySQL effective_to check
            expired_res = await retriever.retrieve(
                session,
                "一线城市住宿标准每晚多少",
                user_roles={"employee"},
                ref_date=date(2028, 1, 1),
            )
            assert len(expired_res.evidences) == 0

            # Multi-facet query triggers at most 1 reflective re-search when a facet is missing
            multi_res = await retriever.retrieve(
                session,
                "去上海出差住宿标准和到会缓冲时间以及谁批",
                user_roles={"employee"},
                ref_date=date(2027, 3, 10),
                enable_reflection=True,
            )
            assert 1 <= len(multi_res.evidences) <= 3

        # 3. Single-path degradation (T45): Qdrant unavailable -> explicit degraded_paths=("qdrant",)
        broken_qdrant = QdrantPolicyStore("http://127.0.0.1:1", timeout=0.5)
        try:
            deg_retriever = HybridPolicyRetriever(qdrant_store=broken_qdrant, embedder=embedder)
            async with test_session_factory() as session:
                deg_res = await deg_retriever.retrieve(
                    session,
                    "一线城市住宿上限每晚600元",
                    user_roles={"employee"},
                    ref_date=date(2027, 3, 10),
                )
            assert "qdrant" in deg_res.degraded_paths
            assert any(e.clause_id == "CL-TRIP-02" for e in deg_res.evidences)
        finally:
            broken_qdrant.close()

        # 4. /api/health probes bm25="ok" and travel_mcp="ok" when wired
        mcp_gw = TravelMCPGateway(mode="replay")
        try:
            app = create_app(
                db_engine=test_engine,
                checkpoint_manager=test_checkpoint_manager,
                travel_mcp_gateway=mcp_gw,
                use_test_db=True,
            )
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                h_resp = await client.get("/api/health")
            assert h_resp.status_code == 200
            h_body = h_resp.json()
            assert h_body["status"] == "ok", h_body["components"]
            assert h_body["components"]["bm25"] == "ok"
            assert h_body["components"]["travel_mcp"] == "ok"
        finally:
            await mcp_gw.close()
    finally:
        for col in created_collections:
            qdrant_store.delete_collection(col)
        qdrant_store.close()
