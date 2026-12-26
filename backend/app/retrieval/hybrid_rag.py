from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.db.models import PolicyClause, PolicyDocument, PolicyIndexVersion
from backend.app.retrieval.bm25_index import BM25PolicyIndex
from backend.app.retrieval.embeddings import Embedder
from backend.app.retrieval.qdrant_store import QdrantPolicyStore

RetrievalMode = Literal["hybrid", "bm25_only", "qdrant_only"]
RRF_K = 60
FUSED_TOP_K = 5
MAX_FINAL_EVIDENCES = 3

# Deterministic facet-to-rewrite mapping for reflective gap detection (no 3rd Agent).
_FACET_RULES: tuple[tuple[tuple[str, ...], tuple[str, ...], str], ...] = (
    (
        ("审批", "几级", "谁批", "流程", "主管", "hr"),
        ("审批", "主管", "人力资源"),
        "审批流程 主管 HR 一级 二级",
    ),
    (
        ("住宿", "酒店", "每晚", "一线", "补贴", "伙食", "交通"),
        ("住宿", "每晚", "补贴", "600", "450", "180"),
        "一线城市 住宿上限 每晚600 450 补贴 180",
    ),
    (
        ("预算", "上限", "红线", "5000", "缓冲", "迟到", "到站", "通勤"),
        ("5000", "缓冲", "迟到", "30分钟"),
        "预算红线 5000 缓冲时间 30分钟 迟到风险",
    ),
    (
        ("半天", "整天", "跨年", "自然年", "拆单"),
        ("整天", "半天", "跨年", "自然年"),
        "整天申请 不支持半天假 同一自然年 跨年拆单",
    ),
    (
        ("节假日", "周末", "工作日", "冲突", "会议"),
        ("工作日历", "法定节假日", "已排会议"),
        "工作日历 法定节假日 周末 会议冲突 改期",
    ),
    (
        ("午休", "工作时段", "时长", "步长", "15", "180", "09:00"),
        ("09:00", "午休", "15", "180"),
        "09:00-12:00 13:00-18:00 午休 15 180分钟 步长",
    ),
    (
        ("改期", "组织者", "隐私", "忙闲", "他人"),
        ("组织者", "改期请求", "隐私", "泄露"),
        "会议组织者 改期请求 忙闲隐私 不得泄露",
    ),
    (
        ("交接", "连续5", "5个工作日", "复核", "内部"),
        ("连续5", "交接", "复核"),
        "HR复核 连续5个工作日 工作交接",
    ),
)


@dataclass(frozen=True)
class PolicyEvidence:
    clause_id: str
    document_id: str
    document_code: str
    document_title: str
    category: str
    clause_no: str
    heading: str
    content: str
    visibility: str
    rrf_score: float


@dataclass(frozen=True)
class RetrievalResult:
    query: str
    mode: RetrievalMode
    index_version_id: str | None
    evidences: tuple[PolicyEvidence, ...]
    degraded_paths: tuple[str, ...]
    reflection_triggered: bool = False
    reflection_query: str | None = None
    fused_candidate_count: int = 0


def rrf_fuse(
    ranked_lists: Sequence[Sequence[tuple[str, float]]],
    *,
    k: int = RRF_K,
) -> list[tuple[str, float]]:
    """Reciprocal Rank Fusion: score(d) = sum(1 / (k + rank)) with 1-indexed ranks."""
    scores: dict[str, float] = {}
    for ranked in ranked_lists:
        for rank, (doc_id, _raw_score) in enumerate(ranked, start=1):
            scores[doc_id] = scores.get(doc_id, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))


def allowed_visibilities_for_roles(roles: set[str]) -> set[str]:
    vis = {"all"}
    for r in roles:
        if r in {"employee", "manager", "hr"}:
            vis.add(r)
        if r == "admin":
            vis.update({"employee", "manager", "hr"})
    return vis


def detect_evidence_gaps(query: str, evidences: Sequence[PolicyEvidence]) -> str | None:
    """Deterministically detect missing query facets not covered by initial Top-3 evidences."""
    q_lower = query.lower()
    combined_evidence = " ".join(f"{e.heading} {e.content}" for e in evidences).lower()

    gap_terms: list[str] = []
    for query_triggers, evidence_markers, rewrite_snippet in _FACET_RULES:
        if any(t in q_lower for t in query_triggers) and not any(
            m in combined_evidence for m in evidence_markers
        ):
            gap_terms.append(rewrite_snippet)

    if not gap_terms:
        return None
    return " ".join(gap_terms)


class HybridPolicyRetriever:
    """Hybrid Qdrant + jieba BM25 + RRF retriever with MySQL verification and 1x reflection."""

    def __init__(
        self,
        *,
        qdrant_store: QdrantPolicyStore | None,
        embedder: Embedder | None,
        bm25_index: BM25PolicyIndex | None = None,
        qdrant_collection: str | None = None,
        index_version_id: str | None = None,
    ) -> None:
        self._qdrant = qdrant_store
        self._embedder = embedder
        self._bm25 = bm25_index
        self._collection = qdrant_collection
        self._index_version_id = index_version_id

    async def _resolve_active_index(
        self,
        session: AsyncSession,
    ) -> tuple[str | None, str | None, BM25PolicyIndex | None, list[str]]:
        degraded: list[str] = []
        if self._collection is not None or self._bm25 is not None:
            return self._index_version_id, self._collection, self._bm25, degraded

        active = (
            await session.execute(
                select(PolicyIndexVersion)
                .where(
                    PolicyIndexVersion.is_active.is_(True),
                    PolicyIndexVersion.status == "active",
                )
                .order_by(PolicyIndexVersion.published_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if active is None:
            return None, None, None, ["qdrant", "bm25"]

        bm25_obj: BM25PolicyIndex | None = None
        snap_path = Path(active.bm25_snapshot_path)
        if snap_path.exists():
            try:
                bm25_obj = BM25PolicyIndex.load(snap_path)
            except Exception:  # noqa: BLE001
                degraded.append("bm25")
        else:
            degraded.append("bm25")

        return active.id, active.qdrant_collection, bm25_obj, degraded

    async def _recall_once(
        self,
        query: str,
        *,
        mode: RetrievalMode,
        collection_name: str | None,
        bm25_index: BM25PolicyIndex | None,
        allowed_visibilities: set[str],
        category: str | None,
        ref_date: date,
    ) -> tuple[list[tuple[str, float]], list[str]]:
        degraded: list[str] = []
        ranked_lists: list[list[tuple[str, float]]] = []

        async def _run_bm25() -> list[tuple[str, float]]:
            if bm25_index is None:
                raise RuntimeError("BM25 index unavailable")
            return await asyncio.to_thread(
                bm25_index.search,
                query,
                allowed_visibilities=allowed_visibilities,
                category=category,
                ref_date=ref_date,
                top_k=10,
            )

        async def _run_qdrant() -> list[tuple[str, float]]:
            if self._qdrant is None or self._embedder is None or not collection_name:
                raise RuntimeError("Qdrant store or embedder unavailable")
            vec = await asyncio.to_thread(self._embedder.embed_query, query)
            return await asyncio.to_thread(
                self._qdrant.search,
                collection_name,
                vec,
                allowed_visibilities=allowed_visibilities,
                category=category,
                ref_date=ref_date,
                top_k=10,
            )

        if mode == "bm25_only":
            try:
                ranked_lists.append(await _run_bm25())
            except Exception:  # noqa: BLE001
                degraded.append("bm25")
        elif mode == "qdrant_only":
            try:
                ranked_lists.append(await _run_qdrant())
            except Exception:  # noqa: BLE001
                degraded.append("qdrant")
        else:
            bm25_res, qdrant_res = await asyncio.gather(
                _run_bm25(),
                _run_qdrant(),
                return_exceptions=True,
            )
            if isinstance(bm25_res, Exception):
                degraded.append("bm25")
            else:
                ranked_lists.append(bm25_res)

            if isinstance(qdrant_res, Exception):
                degraded.append("qdrant")
            else:
                ranked_lists.append(qdrant_res)

        fused = rrf_fuse(ranked_lists, k=RRF_K)
        return fused[:FUSED_TOP_K], degraded

    async def _verify_against_mysql(
        self,
        session: AsyncSession,
        fused_top5: list[tuple[str, float]],
        *,
        allowed_visibilities: set[str],
        category: str | None,
        ref_date: date,
    ) -> list[PolicyEvidence]:
        if not fused_top5:
            return []

        score_map = dict(fused_top5)
        clause_ids = [cid for cid, _ in fused_top5]
        stmt = (
            select(PolicyClause, PolicyDocument)
            .join(PolicyDocument, PolicyClause.document_id == PolicyDocument.id)
            .where(PolicyClause.id.in_(clause_ids))
        )
        rows = (await session.execute(stmt)).all()
        verified_by_id: dict[str, PolicyEvidence] = {}

        for clause, doc in rows:
            if not clause.is_active or not doc.is_active:
                continue
            if clause.visibility not in allowed_visibilities or doc.visibility not in allowed_visibilities:
                continue
            if category is not None and doc.category != category:
                continue
            if clause.effective_from > ref_date or doc.effective_from > ref_date:
                continue
            if clause.effective_to is not None and clause.effective_to < ref_date:
                continue
            if doc.effective_to is not None and doc.effective_to < ref_date:
                continue

            verified_by_id[clause.id] = PolicyEvidence(
                clause_id=clause.id,
                document_id=doc.id,
                document_code=doc.code,
                document_title=doc.title,
                category=doc.category,
                clause_no=clause.clause_no,
                heading=clause.heading,
                content=clause.content,
                visibility=clause.visibility,
                rrf_score=score_map[clause.id],
            )

        ordered = [verified_by_id[cid] for cid in clause_ids if cid in verified_by_id]
        return ordered[:MAX_FINAL_EVIDENCES]

    async def retrieve(
        self,
        session: AsyncSession,
        query: str,
        *,
        user_roles: set[str],
        ref_date: date,
        category: str | None = None,
        mode: RetrievalMode = "hybrid",
        enable_reflection: bool = True,
    ) -> RetrievalResult:
        allowed_vis = allowed_visibilities_for_roles(user_roles)
        version_id, collection, bm25_idx, init_degraded = await self._resolve_active_index(session)

        fused1, recall_degraded = await self._recall_once(
            query,
            mode=mode,
            collection_name=collection,
            bm25_index=bm25_idx,
            allowed_visibilities=allowed_vis,
            category=category,
            ref_date=ref_date,
        )
        degraded_set = set(init_degraded) | set(recall_degraded)

        evidences = await self._verify_against_mysql(
            session,
            fused1,
            allowed_visibilities=allowed_vis,
            category=category,
            ref_date=ref_date,
        )

        reflection_triggered = False
        reflection_query: str | None = None

        if enable_reflection:
            gap_query = detect_evidence_gaps(query, evidences)
            if gap_query:
                reflection_triggered = True
                reflection_query = gap_query
                fused2, deg2 = await self._recall_once(
                    gap_query,
                    mode=mode,
                    collection_name=collection,
                    bm25_index=bm25_idx,
                    allowed_visibilities=allowed_vis,
                    category=category,
                    ref_date=ref_date,
                )
                degraded_set.update(deg2)
                # Merge initial & reflection fused lists via RRF, re-verify top 5 -> max 3
                merged_top5 = rrf_fuse([fused1, fused2], k=RRF_K)[:FUSED_TOP_K]
                evidences = await self._verify_against_mysql(
                    session,
                    merged_top5,
                    allowed_visibilities=allowed_vis,
                    category=category,
                    ref_date=ref_date,
                )

        return RetrievalResult(
            query=query,
            mode=mode,
            index_version_id=version_id,
            evidences=tuple(evidences),
            degraded_paths=tuple(sorted(degraded_set)),
            reflection_triggered=reflection_triggered,
            reflection_query=reflection_query,
            fused_candidate_count=len(fused1),
        )
