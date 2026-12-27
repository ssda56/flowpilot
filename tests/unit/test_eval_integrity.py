"""Offline checks for the scorecard, with no outbound API or database access."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from evals import exp1_agent_mode_eval as experiment
from evals import exp3_rag_ablation as rag


def test_case_ids_and_rag_expectations_are_unambiguous() -> None:
    for path, count in [(experiment.CASES_PATH, 36), (rag.CASES_PATH, 30)]:
        cases = json.loads(path.read_text(encoding="utf-8"))
        assert len(cases) == len({case["id"] for case in cases}) == count
        for case in cases:
            assert not set(case.get("expected_clauses", [])) & set(
                case.get("forbidden_clauses", [])
            )


@pytest.mark.parametrize("provider", ["deepseek", "qwen"])
async def test_no_live_key_stops_before_test_db_reset(monkeypatch, provider) -> None:
    setup = AsyncMock()
    monkeypatch.setattr(experiment, "_prepare_eval_db", setup)
    monkeypatch.setattr(experiment.settings, "llm_api_key", "")
    with pytest.raises(experiment.ModelProviderAuthError):
        await experiment.run_experiment(provider=provider, travel_mode="replay", smoke=True)
    setup.assert_not_awaited()


@pytest.mark.parametrize("extra", ["meeting.move", "leave.submit"])
async def test_unexpected_or_duplicate_action_fails(monkeypatch, extra) -> None:
    case = json.loads(experiment.CASES_PATH.read_text(encoding="utf-8"))[0]
    result = {
        "route": case["expected_route"],
        "action_candidates": [{"action_type": "leave.submit"}, {"action_type": extra}],
        "conflicts": {"decision": case["expected_conflict_decision"]},
    }
    graph = SimpleNamespace(ainvoke=AsyncMock(return_value=result))
    monkeypatch.setattr(experiment, "build_oa_workflow", Mock(return_value=graph))
    row = await experiment._run_single_case(
        case,
        agent_mode="delegated",
        session_factory=Mock(),
        model_gateway=Mock(),
        mcp_gateway=Mock(),
        clock=Mock(),
    )
    assert not row["passed"]
    assert "actions=" in row["failure_reason"]


def test_nearest_rank_p95_retains_slow_tail_in_small_group() -> None:
    rows = [
        {
            "latency_ms": n,
            "passed": True,
            "route_correct": True,
            "tool_effective": True,
            "est_tokens": 1,
            "mcp_calls": 0,
            "missed_delegation": False,
            "false_delegation": False,
        }
        for n in (1, 2, 3, 4, 100)
    ]
    assert experiment._summarize_subset(rows)["p95_latency_ms"] == 100
