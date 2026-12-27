"""Experiment 1: Single-Agent vs Delegated Dual-Agent Evaluation (36 cases x 2 modes = 72 runs).

Strictly adheres to:
- Cloud MySQL 8.4 isolation (`flowpilot_test` only via `assert_safe_test_db()`).
- Honest separation between offline `mock + replay` baseline and live LLM/Travel runs.

Usage:
    uv run python evals/exp1_agent_mode_eval.py --provider mock --travel-mode replay
    uv run python evals/exp1_agent_mode_eval.py --provider deepseek --travel-mode replay
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import statistics
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command
from sqlalchemy import func, select, text

from backend.app.config import settings
from backend.app.db.engine import create_async_db_engine, create_session_factory
from backend.app.db.models import Meeting, MeetingParticipant, WorkCalendar
from backend.app.infrastructure.clock import FrozenClock
from backend.app.integrations.model_gateway import (
    ExecutionBudget,
    ModelGateway,
    ModelProviderAuthError,
)
from backend.app.integrations.travel_mcp_client import TravelMCPGateway
from backend.app.workflows.oa_graph import WorkflowDeps, build_oa_workflow
from backend.scripts.seed_data import seed_database
from tests.conftest import _MUTABLE_TABLES, assert_safe_test_db

CASES_PATH = REPO_ROOT / "evals" / "cases" / "exp1_36_cases.json"
REPORTS_DIR = REPO_ROOT / "evals" / "reports"


def _estimate_tokens(text_val: str) -> int:
    # Conservative CJK-friendly token estimate (~1.5 chars/token)
    return max(1, int(len(text_val) / 1.5))


async def _prepare_eval_db() -> Any:
    assert_safe_test_db(settings.test_mysql_url)
    engine = create_async_db_engine(settings.test_mysql_url, pool_size=3, max_overflow=3)
    async with engine.begin() as conn:
        await conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
        for tbl in _MUTABLE_TABLES:
            await conn.execute(text(f"DELETE FROM `{tbl}`"))
        await conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))
        await conn.execute(text(
            "UPDATE leave_balances SET used_days = 0, pending_days = 0, version = 1 WHERE year = 2027"
        ))

    sf = create_session_factory(engine)
    async with sf() as session:
        cal_cnt = (await session.execute(select(func.count(WorkCalendar.cal_date)))).scalar_one()
        await seed_database(session, skip_calendar_if_populated=(cal_cnt >= 365))

        # Seed a conflicting meeting on 2027-05-11 10:00-11:00 +08:00 for composite leave+meeting cases
        now = datetime(2027, 5, 1, 1, 0, tzinfo=UTC)
        mtg = Meeting(
            id="MTG-EXP1-CONFLICT",
            title="架构评审例会",
            organizer_id="E01",
            location="线上会议室",
            start_at=datetime(2027, 5, 11, 2, 0, tzinfo=UTC),
            end_at=datetime(2027, 5, 11, 3, 0, tzinfo=UTC),
            status="scheduled",
            version=1,
            created_at=now,
            updated_at=now,
        )
        session.add(mtg)
        await session.flush()
        session.add_all(
            [
                MeetingParticipant(meeting_id=mtg.id, user_id="E01"),
                MeetingParticipant(meeting_id=mtg.id, user_id="E02"),
            ]
        )
        await session.commit()
    return engine, sf


async def _run_single_case(
    case: dict[str, Any],
    *,
    agent_mode: str,
    session_factory: Any,
    model_gateway: ModelGateway,
    mcp_gateway: TravelMCPGateway,
    clock: FrozenClock,
) -> dict[str, Any]:
    traces: list[dict[str, Any]] = []

    def _on_trace(
        agent_name: str,
        call_type: str,
        target_name: str,
        call_status: str,
        latency_ms: int,
        inp: dict[str, Any],
        out: dict[str, Any],
    ) -> None:
        traces.append(
            {
                "agent_name": agent_name,
                "call_type": call_type,
                "target_name": target_name,
                "status": call_status,
                "latency_ms": latency_ms,
                "input_summary": inp,
                "output_summary": out,
            }
        )

    budget = ExecutionBudget()
    deps = WorkflowDeps(
        session_factory=session_factory,
        model_gateway=model_gateway,
        mcp_gateway=mcp_gateway,
        retriever=None,
        budget=budget,
        clock=clock,
        on_trace=_on_trace,
    )
    graph = build_oa_workflow(deps, checkpointer=MemorySaver())
    run_id = f"EVAL-{agent_mode.upper()}-{case['id']}"
    config = {"configurable": {"thread_id": run_id}}

    t0 = time.perf_counter()
    error_text: str | None = None
    result: dict[str, Any] = {}
    interrupt_seen: str | None = None
    try:
        result = await graph.ainvoke(
            {
                "run_id": run_id,
                "thread_id": run_id,
                "user_id": case["user_id"],
                "user_roles": case["user_roles"],
                "input_text": case["input_text"],
                "agent_mode": agent_mode,
                "constraints": dict(case.get("constraints", {})),
            },
            config=config,
        )
        if "__interrupt__" in result:
            raw_int = result["__interrupt__"][0]
            val = getattr(raw_int, "value", raw_int)
            interrupt_seen = str(val.get("interrupt_type", "")) if isinstance(val, dict) else "unknown"
            if "resume_payload" in case:
                result = await graph.ainvoke(
                    Command(resume=case["resume_payload"]),
                    config=config,
                )
    except ModelProviderAuthError:
        raise
    except Exception as exc:  # noqa: BLE001
        error_text = type(exc).__name__
    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    actual_route = result.get("route")
    route_correct = actual_route == case["expected_route"]

    # Check action candidates
    emitted_actions = [c["action_type"] for c in result.get("action_candidates", [])]
    expected_actions = case.get("expected_action_types", [])
    actions_match = sorted(expected_actions) == sorted(emitted_actions)

    # Check conflict decision if specified
    expected_conflict = case.get("expected_conflict_decision")
    actual_conflict = (result.get("conflicts") or {}).get("decision")
    conflict_match = expected_conflict is None or actual_conflict == expected_conflict

    # Check interrupt type if specified
    expected_int = case.get("expected_interrupt_type")
    interrupt_match = interrupt_seen == expected_int

    # Check external travel quality: delegated resolves origin/dest + plan_route;
    # single mode skips plan_route (no origin_place_id / destination_place_id).
    travel_plan = result.get("travel_plan") or {}
    route_resolved = bool(
        travel_plan.get("origin_place_id")
        and travel_plan.get("destination_place_id")
        and not travel_plan.get("degraded")
    )
    expect_non_degraded = bool(case.get("expect_non_degraded_route", False))
    travel_quality_ok = (not expect_non_degraded) or route_resolved

    passed = (
        error_text is None
        and route_correct
        and actions_match
        and conflict_match
        and interrupt_match
        and travel_quality_ok
    )

    actually_delegated = budget.travel_llm_used > 0
    requires_external = bool(case.get("requires_external_travel", False))
    missed_delegation = requires_external and not actually_delegated
    false_delegation = (not requires_external) and actually_delegated

    # Tool selection effectiveness:
    # - Non-travel case: effective if mcp_calls_used == 0 and route_correct
    # - Travel case: effective if mcp_calls_used > 0 and origin/destination + plan_route resolved
    if requires_external:
        tool_effective = budget.mcp_calls_used > 0 and route_resolved
    else:
        tool_effective = budget.mcp_calls_used == 0 and route_correct

    # Token estimate (heuristic only, never provider billing data)
    base_prompt_tokens = _estimate_tokens(case["input_text"]) + 240 * budget.office_llm_used
    travel_tokens = 320 * budget.travel_llm_used
    output_tokens = _estimate_tokens(json.dumps(result.get("summary", ""), ensure_ascii=False)) + (
        140 * (budget.office_llm_used + budget.travel_llm_used)
    )
    est_tokens = base_prompt_tokens + travel_tokens + output_tokens

    failure_reason: str | None = None
    if not passed:
        reasons: list[str] = []
        if error_text:
            reasons.append(f"exception={error_text}")
        if not route_correct:
            reasons.append(f"route={actual_route}!=expected({case['expected_route']})")
        if not actions_match:
            reasons.append(f"actions={emitted_actions}!=expected({expected_actions})")
        if not conflict_match:
            reasons.append(f"conflict={actual_conflict}!=expected({expected_conflict})")
        if not interrupt_match:
            reasons.append(f"interrupt={interrupt_seen}!=expected({expected_int})")
        if not travel_quality_ok:
            reasons.append(
                f"travel_route_not_resolved(degraded={travel_plan.get('degraded')}, "
                f"origin_id={travel_plan.get('origin_place_id')}, "
                f"dest_id={travel_plan.get('destination_place_id')})"
            )
        failure_reason = "; ".join(reasons)

    return {
        "case_id": case["id"],
        "category": case["category"],
        "group": case["group"],
        "requires_external_travel": requires_external,
        "complex_trip": bool(case.get("complex_trip", False)),
        "agent_mode": agent_mode,
        "passed": passed,
        "route_correct": route_correct,
        "actual_route": actual_route,
        "tool_effective": tool_effective,
        "actually_delegated": actually_delegated,
        "missed_delegation": missed_delegation,
        "false_delegation": false_delegation,
        "office_llm_calls": budget.office_llm_used,
        "travel_llm_calls": budget.travel_llm_used,
        "mcp_calls": budget.mcp_calls_used,
        "latency_ms": latency_ms,
        "est_tokens": est_tokens,
        "emitted_actions": emitted_actions,
        "interrupt": interrupt_seen,
        "failure_reason": failure_reason,
    }


def _summarize_subset(rows: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    if n == 0:
        return {
            "count": 0,
            "pass_rate": 0.0,
            "route_accuracy": 0.0,
            "tool_effectiveness": 0.0,
            "avg_latency_ms": 0.0,
            "p95_latency_ms": 0.0,
            "avg_tokens": 0.0,
            "avg_mcp_calls": 0.0,
            "missed_delegation_count": 0,
            "false_delegation_count": 0,
        }
    lats = sorted(r["latency_ms"] for r in rows)
    p95_idx = min(n - 1, math.ceil(0.95 * n) - 1)
    return {
        "count": n,
        "pass_rate": round(sum(1 for r in rows if r["passed"]) / n * 100.0, 2),
        "route_accuracy": round(sum(1 for r in rows if r["route_correct"]) / n * 100.0, 2),
        "tool_effectiveness": round(sum(1 for r in rows if r["tool_effective"]) / n * 100.0, 2),
        "avg_latency_ms": round(statistics.mean(lats), 2),
        "p95_latency_ms": round(lats[p95_idx], 2),
        "avg_tokens": round(statistics.mean(r["est_tokens"] for r in rows), 1),
        "avg_mcp_calls": round(statistics.mean(r["mcp_calls"] for r in rows), 2),
        "missed_delegation_count": sum(1 for r in rows if r["missed_delegation"]),
        "false_delegation_count": sum(1 for r in rows if r["false_delegation"]),
    }


async def run_experiment(*, provider: str, travel_mode: str, smoke: bool = False) -> dict[str, Any]:
    cases: list[dict[str, Any]] = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    assert len(cases) == 36, f"Expected 36 cases, got {len(cases)}"

    if smoke:
        cases = [c for c in cases if c["id"] in {"E1-L01", "E1-M01", "E1-T01"}]
        if len(cases) != 3:
            raise ValueError("Expected leave, meeting and trip smoke cases")
    if provider != "mock" and not settings.llm_api_key.strip():
        raise ModelProviderAuthError("Set LLM_API_KEY locally before running the live evaluation.")
    engine, sf = await _prepare_eval_db()
    eval_settings = settings.model_copy(
        update={
            "mysql_url": settings.test_mysql_url,
            "checkpoint_db_uri": settings.test_checkpoint_db_uri,
            "llm_provider": provider,
            "travel_mode": travel_mode,
        }
    )
    model_gw = ModelGateway(app_settings=eval_settings)
    mcp_gw = TravelMCPGateway(mode=travel_mode, app_settings=eval_settings)
    clock = FrozenClock(datetime(2027, 5, 1, 2, 0, tzinfo=UTC))

    all_rows: dict[str, list[dict[str, Any]]] = {"single": [], "delegated": []}
    try:
        await mcp_gw.connect()
        for mode in ("single", "delegated"):
            for case in cases:
                row = await _run_single_case(
                    case,
                    agent_mode=mode,
                    session_factory=sf,
                    model_gateway=model_gw,
                    mcp_gateway=mcp_gw,
                    clock=clock,
                )
                all_rows[mode].append(row)
    finally:
        await mcp_gw.close()
        await engine.dispose()

    groups: dict[str, dict[str, Any]] = {}
    for mode in ("single", "delegated"):
        rows = all_rows[mode]
        groups[mode] = {
            "all": _summarize_subset(rows),
            "single_domain": _summarize_subset([r for r in rows if r["group"] == "single_domain"]),
            "composite": _summarize_subset([r for r in rows if r["group"] == "composite"]),
            "complex_trip": _summarize_subset([r for r in rows if r["complex_trip"]]),
            "requires_external_travel": _summarize_subset(
                [r for r in rows if r["requires_external_travel"]]
            ),
            "actually_delegated": _summarize_subset(
                [r for r in rows if r["actually_delegated"]]
            ),
        }

    failures = [
        r for mode in ("single", "delegated") for r in all_rows[mode] if not r["passed"]
    ]

    report = {
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "run_mode": {
            "llm_provider": provider,
            "model": settings.llm_model if provider != "mock" else "mock",
            "travel_mode": travel_mode,
            "is_offline_baseline": (provider == "mock" and travel_mode == "replay"),
            "live_llm_status": "真实模型（DeepSeek/Qwen）待联调"
            if provider == "mock"
            else f"请求模型 {provider}，调用失败计入未通过",
            "checkpointer": "MemorySaver (offline eval acceleration; production/tests use AIOMySQLSaver)",
        },
        "dataset_summary": {
            "total_cases": len(cases),
            "total_runs": len(cases) * 2,
            "by_category": {
                cat: sum(1 for c in cases if c["category"] == cat)
                for cat in ("leave", "meeting", "trip", "composite", "clarify_or_unsupported")
            },
            "composite_with_external_travel": sum(
                1 for c in cases if c["category"] == "composite" and c["requires_external_travel"]
            ),
        },
        "groups": groups,
        "failures": failures,
        "results": all_rows,
    }
    return report


def _render_markdown(report: dict[str, Any]) -> str:
    rm = report["run_mode"]
    ds = report["dataset_summary"]
    g_single = report["groups"]["single"]
    g_del = report["groups"]["delegated"]

    lines = [
        "# 实验一：单 Agent vs 双 Agent 委派对照评测报告",
        "",
        f"- **生成时间 (UTC)**：`{report['generated_at_utc']}`",
        f"- **运行模式**：`LLM_PROVIDER={rm['llm_provider']}` · `TRAVEL_MODE={rm['travel_mode']}`",
        f"- {rm['live_llm_status']}。模型配置为 `{rm['model']}`。",
        (f"- **评测规模**：共 `{ds['total_cases']}` 条人工标注用例 × 2 种模式 = `{ds['total_runs']}` 次执行"
        f"（年假 {ds['by_category']['leave']}、会议 {ds['by_category']['meeting']}、"
        f"差旅 {ds['by_category']['trip']}、组合 {ds['by_category']['composite']}"
        f"[其中 {ds['composite_with_external_travel']} 条涉及外部路线/天气]、"
        f"信息不足/范围外 {ds['by_category']['clarify_or_unsupported']}）。"),
        "",
        "## 1. 分组对照总表（`AGENT_MODE=single` vs `AGENT_MODE=delegated`）",
        "",
        "| 分组 | 模式 | 用例数 | 任务通过率 | 路由准确率 | 工具选择有效率 | 平均耗时 (ms) | P95 耗时 (ms) | 平均估算 Token | 均值 MCP 调用 | 漏派数 | 误派数 |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]

    group_labels = [
        ("all", "全部 (All)"),
        ("single_domain", "单域 (Single-Domain)"),
        ("composite", "组合 (Composite)"),
        ("complex_trip", "复杂差旅 (Complex Trip)"),
        ("requires_external_travel", "预标外部工具"),
        ("actually_delegated", "实际委派"),
    ]
    for key, label in group_labels:
        for mode_key, mode_label in (("single", "single"), ("delegated", "delegated")):
            m = g_single[key] if mode_key == "single" else g_del[key]
            lines.append(
                f"| {label} | `{mode_label}` | {m['count']} | {m['pass_rate']}% | "
                f"{m['route_accuracy']}% | {m['tool_effectiveness']}% | "
                f"{m['avg_latency_ms']} | {m['p95_latency_ms']} | {m['avg_tokens']} | "
                f"{m['avg_mcp_calls']} | {m['missed_delegation_count']} | {m['false_delegation_count']} |"
            )

    lines += [
        "",
        "## 2. 如何解读结果",
        "",
        "通过需要路由、操作类型及数量、中断类型全部正确，还需满足用例指定的冲突裁决和路线要求。",
        "外部任务的工具有效性要求实际调用 MCP 并解析起终点且未降级。其余任务要求路由正确且未调用 MCP。",
        "单 Agent 与委派模式具有不同工具路径，因此差距包含工具可用性的影响。Mock 路由使用规则，不能据此推断真实模型准确率。",
        "P95 取排序后的第 ⌈0.95 × n⌉ 个观测值。Token 为启发式估算，不用于费用结算。空分组不参与比较。",
        "",
        "## 3. 逐例复盘",
        "",
        "| 用例 | 模式 | 未通过原因 |",
        "|---|---|---|",
    ]
    for row in report["failures"]:
        lines.append(f"| {row['case_id']} | {row['agent_mode']} | {row['failure_reason']} |")
    if not report["failures"]:
        lines.append("| — | — | 全部通过 |")
    lines += ["", "完整记录见同名 JSON 文件，按 case_id 对齐两种模式。"]

    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Run FlowPilot Experiment 1 (Single vs Delegated).")
    parser.add_argument("--provider", choices=["mock", "deepseek", "qwen"], default="mock")
    parser.add_argument("--travel-mode", choices=["replay", "live"], default="replay")
    parser.add_argument("--smoke", action="store_true", help="Only three cases per mode")
    args = parser.parse_args()
    if args.provider != "mock":
        if not settings.llm_api_key.strip():
            parser.error("Missing LLM_API_KEY. No external request made.")
        if settings.llm_provider != args.provider:
            parser.error("LLM_PROVIDER must match --provider. Check LLM_MODEL before running.")

    try:
        report = asyncio.run(run_experiment(
            provider=args.provider, travel_mode=args.travel_mode, smoke=args.smoke,
        ))
    except ModelProviderAuthError:
        parser.error("Provider authentication failed. No mock fallback or report written.")
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    suffix = "" if report["run_mode"]["is_offline_baseline"] else f"_{args.provider}_{args.travel_mode}"
    if args.smoke:
        suffix += "_smoke"
    json_path = REPORTS_DIR / f"exp1_agent_mode_report{suffix}.json"
    md_path = REPORTS_DIR / f"exp1_agent_mode_report{suffix}.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(_render_markdown(report), encoding="utf-8")
    print(f"Wrote {json_path} and {md_path}")
    print("ALL single   :", report["groups"]["single"]["all"])
    print("ALL delegated:", report["groups"]["delegated"]["all"])
    if args.smoke and any(not row["passed"] for row in report["results"]["delegated"]):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
