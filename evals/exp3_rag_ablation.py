"""Experiment 3: 30-case Policy RAG 4-group ablation (BM25 / Qdrant / RRF / RRF + Reflection).

Runs strictly against `flowpilot_test` (never touches non-test DBs) and cleans up its
temporary Qdrant collection after generating the report.

Outputs:
- evals/reports/exp3_rag_ablation_report.json
- evals/reports/exp3_rag_ablation_report.md

Usage:
    uv run python evals/exp3_rag_ablation.py
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import time
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from sqlalchemy import func, select

from backend.app.config import settings
from backend.app.db.engine import create_async_db_engine, create_session_factory
from backend.app.db.models import PolicyClause
from backend.app.retrieval.bm25_index import BM25PolicyIndex
from backend.app.retrieval.embeddings import get_local_embedder
from backend.app.retrieval.hybrid_rag import HybridPolicyRetriever, RetrievalMode
from backend.app.retrieval.qdrant_store import QdrantPolicyStore
from backend.scripts.policy_index import build_and_publish_index
from backend.scripts.seed_data import seed_database
from tests.conftest import assert_safe_test_db

CASES_PATH = REPO_ROOT / "evals" / "cases" / "exp3_rag_30_cases.json"
REPORTS_DIR = REPO_ROOT / "evals" / "reports"

ABLATION_GROUPS: tuple[tuple[str, RetrievalMode, bool], ...] = (
    ("BM25", "bm25_only", False),
    ("Qdrant", "qdrant_only", False),
    ("RRF", "hybrid", False),
    ("RRF+Reflection", "hybrid", True),
)


async def run_ablation() -> dict[str, Any]:
    assert_safe_test_db(settings.test_mysql_url)
    cases: list[dict[str, Any]] = json.loads(CASES_PATH.read_text(encoding="utf-8"))

    engine = create_async_db_engine(settings.test_mysql_url, pool_size=2, max_overflow=2)
    session_factory = create_session_factory(engine)
    embedder = get_local_embedder(settings.embedding_model)
    qdrant_store = QdrantPolicyStore(settings.qdrant_url)
    collection_to_cleanup: str | None = None

    try:
        with tempfile.TemporaryDirectory(prefix="fp_exp3_") as tmp_dir:
            async with session_factory() as session:
                clause_cnt = (
                    await session.execute(select(func.count(PolicyClause.id)))
                ).scalar_one()
                if clause_cnt == 0:
                    await seed_database(session)
                ver = await build_and_publish_index(
                    session,
                    qdrant_url=settings.qdrant_url,
                    embedder=embedder,
                    snapshot_dir=Path(tmp_dir),
                    collection_prefix="fp_eval_exp3_",
                )
                collection_to_cleanup = ver.qdrant_collection

            bm25_loaded = BM25PolicyIndex.load(Path(ver.bm25_snapshot_path))
            retriever = HybridPolicyRetriever(
                qdrant_store=qdrant_store,
                embedder=embedder,
                bm25_index=bm25_loaded,
                qdrant_collection=ver.qdrant_collection,
                index_version_id=ver.id,
            )
            group_summaries: list[dict[str, Any]] = []

            for group_name, mode, enable_reflection in ABLATION_GROUPS:
                details = []
                recall_sum = 0.0
                expected_cases = 0
                full_hit_cases = 0
                violations = 0
                reflection_count = 0
                latencies_ms: list[float] = []

                async with session_factory() as session:
                    for case in cases:
                        t0 = time.perf_counter()
                        res = await retriever.retrieve(
                            session,
                            case["query"],
                            user_roles=set(case["roles"]),
                            ref_date=date.fromisoformat(case["ref_date"]),
                            mode=mode,
                            enable_reflection=enable_reflection,
                        )
                        latencies_ms.append((time.perf_counter() - t0) * 1000.0)
                        if res.reflection_triggered:
                            reflection_count += 1

                        recalled = {e.clause_id for e in res.evidences}
                        expected = set(case["expected_clauses"])
                        forbidden = set(case["forbidden_clauses"])

                        details.append({
                            "id": case["id"],
                            "missing": sorted(expected - recalled),
                            "forbidden_hits": sorted(recalled & forbidden),
                            "reflected": res.reflection_triggered,
                        })
                        if recalled.intersection(forbidden):
                            violations += 1

                        if expected:
                            expected_cases += 1
                            recall_sum += len(recalled.intersection(expected)) / len(expected)
                            if expected.issubset(recalled):
                                full_hit_cases += 1
                        else:
                            # Negative/expired/forbidden case: full hit if 0 forbidden recalled
                            if not recalled.intersection(forbidden):
                                full_hit_cases += 1

                group_summaries.append(
                    {
                        "group": group_name,
                        "positive_cases": expected_cases,
                        "details": details,
                        "mode": mode,
                        "reflection": enable_reflection,
                        "total_cases": len(cases),
                        "recall_at_3": round(recall_sum / max(1, expected_cases), 4),
                        "full_hit_rate": round(full_hit_cases / len(cases), 4),
                        "policy_violation_count": violations,
                        "reflection_triggers": reflection_count,
                        "avg_latency_ms": round(sum(latencies_ms) / len(latencies_ms), 2),
                    }
                )

        return {
            "generated_at": datetime.now(UTC).isoformat(),
            "embedding_model": embedder.model_name,
            "total_cases": len(cases),
            "groups": group_summaries,
        }
    finally:
        if collection_to_cleanup:
            qdrant_store.delete_collection(collection_to_cleanup)
        qdrant_store.close()
        await engine.dispose()


def _render_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# 实验三：30 条制度用例 4 组消融评测报告",
        "",
        f"- 生成时间（UTC）：`{report['generated_at']}`",
        f"- 本地中文向量模型：`{report['embedding_model']}`（512 维）",
        f"- 测试集规模：`{report['total_cases']}` 条（含单条件、多条件、角色可见性、过期时间过滤）",
        "",
        "| 评测组 | Recall@3 | 完整命中率 | 越权/过期违规数 | 反思补搜次数 | 平均延迟 (ms) |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for g in report["groups"]:
        lines.append(
            f"| {g['group']} | {g['recall_at_3']:.2%} | {g['full_hit_rate']:.2%} | "
            f"{g['policy_violation_count']} | {g['reflection_triggers']} | {g['avg_latency_ms']} |"
        )
    lines += [
        "",
        "## 漏召回与权限检查",
        "",
        f"Recall@3 对 {report['groups'][0]['positive_cases']} 条含目标条款的正例逐条计算后取平均。",
        "完整命中率包含负例，负例以未返回禁用条款为通过。违规数只统计标注集合中的禁用条款。",
        "",
    ]
    for group in report["groups"]:
        for case in group["details"]:
            if case["missing"] or case["forbidden_hits"]:
                lines.append(
                    f"- {group['group']} · {case['id']} · 缺失 {case['missing']} · "
                    f"禁用命中 {case['forbidden_hits']} · 补搜 {case['reflected']}"
                )
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    report = asyncio.run(run_ablation())
    json_path = REPORTS_DIR / "exp3_rag_ablation_report.json"
    md_path = REPORTS_DIR / "exp3_rag_ablation_report.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(_render_markdown(report), encoding="utf-8")
    print(f"Wrote {json_path} and {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
