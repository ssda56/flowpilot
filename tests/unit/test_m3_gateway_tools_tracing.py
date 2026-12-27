from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.infrastructure.clock import FrozenClock
from backend.app.infrastructure.tracing import (
    TraceEvent,
    TracingExporter,
    sanitize_trace_payload,
)
from backend.app.integrations.model_gateway import (
    BudgetExhaustedError,
    ExecutionBudget,
    ModelGateway,
    ModelOutputFormatError,
    ModelProviderAuthError,
    ModelTimeoutError,
)
from backend.app.integrations.oa_tools import (
    ALLOWED_OFFICE_TOOLS,
    ToolRuntimeContext,
    build_readonly_oa_tools,
)
from backend.app.workflows import oa_graph


class _DummyOut(BaseModel):
    answer: str


async def test_model_gateway_mock_modes_repair_and_live_auth_no_fallback_t37() -> None:
    # 1. Timeout fault
    gw_timeout = ModelGateway(provider="mock", mock_mode="timeout")
    with pytest.raises(ModelTimeoutError):
        await gw_timeout.invoke_structured(
            agent="office",
            schema=_DummyOut,
            system_prompt="sys",
            user_prompt="hi",
            budget=ExecutionBudget(),
        )

    # 2. Persistent format error -> fails after 1 repair attempt (consumes 2 office LLM calls)
    budget_fail = ExecutionBudget()
    gw_fmt_fail = ModelGateway(provider="mock", mock_mode="format_error")
    with pytest.raises(ModelOutputFormatError):
        await gw_fmt_fail.invoke_structured(
            agent="office",
            schema=_DummyOut,
            system_prompt="sys",
            user_prompt="hi",
            budget=budget_fail,
        )
    assert budget_fail.office_llm_used == 2

    # 3. Single format error repaired on 2nd attempt
    budget_ok = ExecutionBudget()
    gw_repair = ModelGateway(
        provider="mock",
        mock_mode="format_error_once",
        mock_responder=lambda *_args: json.dumps({"answer": "repaired"}),
    )
    out = await gw_repair.invoke_structured(
        agent="office",
        schema=_DummyOut,
        system_prompt="sys",
        user_prompt="hi",
        budget=budget_ok,
    )
    assert out.answer == "repaired"
    assert budget_ok.office_llm_used == 2

    # 4. DeepSeek & Qwen without API key must raise ModelProviderAuthError (NEVER fallback to mock)
    for live_provider in ("deepseek", "qwen"):
        gw_live = ModelGateway(provider=live_provider, api_key="")
        with pytest.raises(ModelProviderAuthError):
            await gw_live.invoke_structured(
                agent="office",
                schema=_DummyOut,
                system_prompt="sys",
                user_prompt="hi",
                budget=ExecutionBudget(),
            )


def test_execution_budget_hard_caps_t22() -> None:
    # Office <= 2, Travel <= 5, Total <= 7
    b = ExecutionBudget()
    b.consume_llm("office")
    b.consume_llm("office")
    with pytest.raises(BudgetExhaustedError, match="budget_exhausted"):
        b.consume_llm("office")

    for _ in range(5):
        b.consume_llm("travel")
    assert b.total_llm_used == 7
    with pytest.raises(BudgetExhaustedError, match="budget_exhausted"):
        b.consume_llm("travel")

    # MCP batch <= 3, MCP total <= 8
    b2 = ExecutionBudget()
    with pytest.raises(BudgetExhaustedError, match="budget_exhausted"):
        b2.consume_mcp_batch(4)
    b2.consume_mcp_batch(3)
    b2.consume_mcp_batch(3)
    b2.consume_mcp_batch(2)
    with pytest.raises(BudgetExhaustedError, match="budget_exhausted"):
        b2.consume_mcp_batch(1)

    # Tool retry <= 1
    b2.consume_tool_retry("search_places")
    with pytest.raises(BudgetExhaustedError, match="budget_exhausted"):
        b2.consume_tool_retry("search_places")

    # Active time <= 60s
    b_time = ExecutionBudget(max_active_seconds=0.0)
    b_time._started_monotonic -= 1.0
    with pytest.raises(BudgetExhaustedError, match="budget_exhausted"):
        b_time.consume_llm("office")


async def test_langchain_readonly_tools_whitelist_and_forbid_extra_identity_t39(
    seeded_test_db: None,
    test_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    clock = FrozenClock(datetime(2027, 3, 10, 2, 0, 0, tzinfo=UTC))
    ctx_e01 = ToolRuntimeContext(
        session_factory=test_session_factory,
        current_user_id="E01",
        current_user_roles=frozenset({"employee"}),
        clock=clock,
    )
    tools = {t.name: t for t in build_readonly_oa_tools(ctx_e01)}
    assert set(tools.keys()) == ALLOWED_OFFICE_TOOLS

    # Passing spoofed user_id / employee_id must be rejected by Pydantic extra="forbid"
    with pytest.raises(ValidationError):
        await tools["get_leave_balance"].ainvoke({"year": 2027, "user_id": "M01"})
    with pytest.raises(ValidationError):
        await tools["get_request_status"].ainvoke({"employee_id": "E02"})

    # Server-injected identity returns E01's 10-day balance
    bal = await tools["get_leave_balance"].ainvoke({"year": 2027})
    assert bal["found"] is True
    assert bal["total_days"] == 10

    # Employee cannot read HR-only policy clause CL-LEAVE-04
    cl_emp = await tools["get_policy_clause"].ainvoke({"clause_id": "CL-LEAVE-04"})
    assert cl_emp["found"] is False

    # HR CAN read CL-LEAVE-04
    ctx_h01 = ToolRuntimeContext(
        session_factory=test_session_factory,
        current_user_id="H01",
        current_user_roles=frozenset({"hr", "employee"}),
        clock=clock,
    )
    hr_tools = {t.name: t for t in build_readonly_oa_tools(ctx_h01)}
    cl_hr = await hr_tools["get_policy_clause"].ainvoke({"clause_id": "CL-LEAVE-04"})
    assert cl_hr["found"] is True


async def test_tracing_sanitizer_bounded_queue_and_degraded_flag_t44() -> None:
    sanitized = sanitize_trace_payload(
        {
            "password": "secret-pw",
            "csrf_token": "tok-123",
            "nested": {
                "api_key": "sk-live-999",
                "uri": "mysql+aiomysql://root:pass%261@1.2.3.4:3306/flowpilot",
            },
            "safe": "hello",
        }
    )
    assert sanitized["password"] == "[REDACTED]"
    assert sanitized["csrf_token"] == "[REDACTED]"
    assert sanitized["nested"]["api_key"] == "[REDACTED]"
    assert "pass%261" not in sanitized["nested"]["uri"]
    assert sanitized["safe"] == "hello"

    # Disabled by default
    disabled = TracingExporter(enabled=False)
    assert disabled.health_status() == "disabled"
    assert disabled.enqueue("RUN-1", "test", {"safe": 1}) is False

    # Enabled with failing exporter -> degrades cleanly without raising
    async def _failing_exporter(_evt: TraceEvent) -> None:
        raise RuntimeError("langfuse down")

    failing = TracingExporter(enabled=True, max_queue_size=2, exporter_fn=_failing_exporter)
    await failing.start()
    try:
        assert failing.enqueue("RUN-1", "ev1", {"password": "pw"}) is True
        await failing.flush(timeout=1.0)
        await asyncio.sleep(0.05)
        assert failing.degraded is True
        assert failing.health_status() == "degraded"
    finally:
        await failing.stop()


@pytest.mark.parametrize(
    ("question", "expected_year"),
    [("查询我的年假余额", 2028), ("查询我 2027 年的年假余额", 2027)],
)
async def test_lookup_balance_year_uses_shanghai_clock_or_explicit_year(
    monkeypatch: pytest.MonkeyPatch, question: str, expected_year: int
) -> None:
    balance = AsyncMock(
        return_value={
            "found": True,
            "total_days": 10,
            "used_days": 2,
            "pending_days": 1,
            "remaining_days": 7,
        }
    )
    tools = [
        SimpleNamespace(name="get_leave_balance", ainvoke=balance),
        SimpleNamespace(name="get_request_status", ainvoke=AsyncMock(return_value={})),
        SimpleNamespace(name="search_policy", ainvoke=AsyncMock(return_value={})),
    ]
    monkeypatch.setattr(oa_graph, "build_readonly_oa_tools", lambda _ctx: tools)
    deps = oa_graph.WorkflowDeps(
        session_factory=Mock(),
        model_gateway=ModelGateway(provider="mock"),
        mcp_gateway=None,
        retriever=None,
        budget=ExecutionBudget(),
        clock=FrozenClock(datetime(2027, 12, 31, 16, 30, tzinfo=UTC)),
    )
    graph = oa_graph.build_oa_workflow(deps, checkpointer=None)
    result = await graph.ainvoke({"input_text": question, "user_id": "E02"})
    balance.assert_awaited_once_with({"year": expected_year})
    assert f"{expected_year}年假余额" in result["summary"]
