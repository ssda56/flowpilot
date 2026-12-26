"""Atomic policy index build, publish, and rollback script (Qdrant + jieba BM25).

Usage:
    uv run python -m backend.scripts.policy_index publish
    uv run python -m backend.scripts.policy_index rollback [--version-id <id>]
"""

from __future__ import annotations

import argparse
import asyncio
import uuid
from pathlib import Path

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.config import settings
from backend.app.db.engine import create_async_db_engine, create_session_factory
from backend.app.db.models import PolicyClause, PolicyDocument, PolicyIndexVersion
from backend.app.infrastructure.clock import Clock, default_clock
from backend.app.retrieval.bm25_index import BM25PolicyIndex, IndexedClauseRecord
from backend.app.retrieval.embeddings import Embedder, get_local_embedder
from backend.app.retrieval.qdrant_store import QdrantPolicyStore

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SNAPSHOT_DIR = REPO_ROOT / "data" / "bm25"


async def build_and_publish_index(
    session: AsyncSession,
    *,
    qdrant_url: str = settings.qdrant_url,
    embedder: Embedder | None = None,
    snapshot_dir: Path = DEFAULT_SNAPSHOT_DIR,
    collection_prefix: str = "fp_policy_",
    clock: Clock = default_clock,
) -> PolicyIndexVersion:
    """Build Qdrant + BM25 index for active policy_clauses and atomically publish version."""
    now = clock.now_utc()
    version_id = f"PIV-{now.strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}"
    collection_name = f"{collection_prefix}{version_id.lower()}"
    snapshot_path = snapshot_dir / f"{version_id}.json"

    resolved_embedder = embedder or get_local_embedder(settings.embedding_model)

    # Load active clauses joined with active documents
    rows = (
        await session.execute(
            select(PolicyClause, PolicyDocument)
            .join(PolicyDocument, PolicyClause.document_id == PolicyDocument.id)
            .where(PolicyClause.is_active.is_(True), PolicyDocument.is_active.is_(True))
            .order_by(PolicyClause.id.asc())
        )
    ).all()

    records = [
        IndexedClauseRecord(
            clause_id=clause.id,
            document_id=doc.id,
            document_code=doc.code,
            document_title=doc.title,
            category=doc.category,
            clause_no=clause.clause_no,
            heading=clause.heading,
            content=clause.content,
            visibility=clause.visibility,
            effective_from=clause.effective_from.isoformat(),
            effective_to=clause.effective_to.isoformat() if clause.effective_to else None,
        )
        for clause, doc in rows
    ]

    # Record building version
    idx_ver = PolicyIndexVersion(
        id=version_id,
        qdrant_collection=collection_name,
        bm25_snapshot_path=str(snapshot_path),
        embedding_model=resolved_embedder.model_name,
        clause_count=len(records),
        status="building",
        is_active=False,
        published_at=None,
        created_at=now,
    )
    session.add(idx_ver)
    await session.commit()

    store = QdrantPolicyStore(qdrant_url)
    try:
        # 1. Build & persist BM25 snapshot
        bm25 = BM25PolicyIndex(records)
        bm25.save(snapshot_path)

        # 2. Embed & upsert into versioned Qdrant collection
        texts = [f"{r.document_title} {r.heading} {r.content}" for r in records]
        vectors = await asyncio.to_thread(resolved_embedder.embed_texts, texts)
        await asyncio.to_thread(
            store.recreate_and_upsert,
            collection_name,
            records,
            vectors,
            vector_dim=resolved_embedder.dim,
        )
    except Exception:
        idx_ver.status = "failed"
        await session.commit()
        raise
    finally:
        store.close()

    # 3. Atomic switch: archive currently active version(s) and activate new version
    pub_time = clock.now_utc()
    await session.execute(
        update(PolicyIndexVersion)
        .where(PolicyIndexVersion.is_active.is_(True))
        .values(is_active=False, status="archived")
    )
    await session.execute(
        update(PolicyIndexVersion)
        .where(PolicyIndexVersion.id == version_id)
        .values(is_active=True, status="active", published_at=pub_time)
    )
    await session.commit()
    await session.refresh(idx_ver)
    return idx_ver


async def rollback_index(
    session: AsyncSession,
    *,
    target_version_id: str | None = None,
    clock: Clock = default_clock,
) -> PolicyIndexVersion:
    """Atomically roll back active policy_index_versions to a previous version."""
    if target_version_id is not None:
        target = (
            await session.execute(
                select(PolicyIndexVersion).where(PolicyIndexVersion.id == target_version_id)
            )
        ).scalar_one_or_none()
    else:
        target = (
            await session.execute(
                select(PolicyIndexVersion)
                .where(
                    PolicyIndexVersion.is_active.is_(False),
                    PolicyIndexVersion.status.in_(("archived", "ready")),
                )
                .order_by(PolicyIndexVersion.published_at.desc(), PolicyIndexVersion.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    if target is None:
        raise RuntimeError("No eligible previous policy_index_versions row found for rollback")

    now = clock.now_utc()
    await session.execute(
        update(PolicyIndexVersion)
        .where(PolicyIndexVersion.is_active.is_(True))
        .values(is_active=False, status="archived")
    )
    await session.execute(
        update(PolicyIndexVersion)
        .where(PolicyIndexVersion.id == target.id)
        .values(is_active=True, status="active", published_at=now)
    )
    await session.commit()
    await session.refresh(target)
    return target


async def _run_cli(args: argparse.Namespace) -> None:
    engine = create_async_db_engine(settings.mysql_url)
    session_factory = create_session_factory(engine)
    try:
        async with session_factory() as session:
            if args.command == "publish":
                ver = await build_and_publish_index(session)
                print(f"Published index version: {ver.id} (clauses={ver.clause_count})")
            elif args.command == "rollback":
                ver = await rollback_index(session, target_version_id=args.version_id)
                print(f"Rolled back active index version to: {ver.id}")
    finally:
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description="FlowPilot Policy Index Manager")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("publish", help="Build and atomically publish a new policy index version")
    p_rb = sub.add_parser("rollback", help="Roll back to a previous policy index version")
    p_rb.add_argument("--version-id", default=None)
    args = parser.parse_args()
    asyncio.run(_run_cli(args))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
