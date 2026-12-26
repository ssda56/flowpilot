from __future__ import annotations

import asyncio
import contextlib
import uuid
from datetime import datetime
from typing import Any

from langgraph.types import Command
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.db.checkpoints import CheckpointManager
from backend.app.db.models import CallTrace, Run, RunEvent, User
from backend.app.infrastructure.clock import Clock, default_clock
from backend.app.infrastructure.tracing import TracingExporter, sanitize_trace_payload
from backend.app.integrations.model_gateway import (
    BudgetExhaustedError,
    ExecutionBudget,
    ModelGateway,
)
from backend.app.integrations.travel_mcp_client import TravelMCPGateway
from backend.app.retrieval.hybrid_rag import HybridPolicyRetriever
from backend.app.services.actions import create_pending_action
from backend.app.workflows.oa_graph import WorkflowDeps, build_oa_workflow


async def append_run_event(
    session: AsyncSession,
    *,
    run_id: str,
    event_type: str,
    payload_json: dict[str, Any],
    now: datetime,
) -> RunEvent:
    max_seq = (
        await session.execute(select(func.coalesce(func.max(RunEvent.seq), 0)).where(RunEvent.run_id == run_id))
    ).scalar_one()
    evt = RunEvent(
        run_id=run_id,
        seq=int(max_seq) + 1,
        event_type=event_type,
        payload_json=sanitize_trace_payload(payload_json),
        created_at=now,
    )
    session.add(evt)
    return evt


def _extract_interrupt_info(result: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    raw_interrupts = result.get("__interrupt__")
    if isinstance(raw_interrupts, (list, tuple)) and raw_interrupts:
        first = raw_interrupts[0]
        int_id = str(getattr(first, "id", "") or f"INT-{uuid.uuid4().hex[:12]}")
        val = getattr(first, "value", first)
        payload = val if isinstance(val, dict) else {"value": val}
        return int_id, payload
    return f"INT-{uuid.uuid4().hex[:12]}", {"question": "请补充信息"}


async def execute_run_graph(
    *,
    run_id: str,
    session_factory: async_sessionmaker[AsyncSession],
    checkpoint_manager: CheckpointManager,
    model_gateway: ModelGateway,
    mcp_gateway: TravelMCPGateway | None,
    retriever: HybridPolicyRetriever | None,
    tracing: TracingExporter,
    clock: Clock = default_clock,
    user_roles: list[str],
    agent_mode: str,
    initial_constraints: dict[str, Any] | None = None,
    resume_value: Any | None = None,
) -> None:
    """Execute or resume a LangGraph run, persisting events, call_traces, and pending_actions."""
    collected_traces: list[dict[str, Any]] = []

    def _on_trace(
        agent_name: str,
        call_type: str,
        target_name: str,
        call_status: str,
        latency_ms: int,
        inp: dict[str, Any],
        out: dict[str, Any],
    ) -> None:
        collected_traces.append(
            {
                "agent_name": agent_name,
                "call_type": call_type,
                "target_name": target_name,
                "status": call_status,
                "latency_ms": max(0, latency_ms),
                "input_summary_json": sanitize_trace_payload(inp),
                "output_summary_json": sanitize_trace_payload(out),
                "created_at": clock.now_utc(),
            }
        )

    async with session_factory() as session:
        run = (await session.execute(select(Run).where(Run.id == run_id))).scalar_one_or_none()
        if run is None or run.status == "cancelled":
            return
        now = clock.now_utc()
        run.status = "running"
        if run.started_at is None:
            run.started_at = now
        run.updated_at = now
        await append_run_event(
            session,
            run_id=run.id,
            event_type="run.running",
            payload_json={"resumed": resume_value is not None, "agent_mode": agent_mode},
            now=now,
        )
        await session.commit()
        user_id = run.user_id
        thread_id = run.thread_id
        input_text = run.input_text

    budget = ExecutionBudget()
    deps = WorkflowDeps(
        session_factory=session_factory,
        model_gateway=model_gateway,
        mcp_gateway=mcp_gateway,
        retriever=retriever,
        budget=budget,
        clock=clock,
        on_trace=_on_trace,
    )
    graph = build_oa_workflow(deps, checkpointer=checkpoint_manager.saver)
    config = {"configurable": {"thread_id": run_id}}

    try:
        if resume_value is not None:
            result = await graph.ainvoke(Command(resume=resume_value), config=config)
        else:
            initial_state = {
                "run_id": run_id,
                "thread_id": thread_id,
                "user_id": user_id,
                "user_roles": user_roles,
                "input_text": input_text,
                "agent_mode": agent_mode,
                "constraints": dict(initial_constraints or {}),
            }
            result = await graph.ainvoke(initial_state, config=config)
    except BudgetExhaustedError as exc:
        await _finalize_failed_run(
            session_factory=session_factory,
            run_id=run_id,
            error_code="budget_exhausted",
            error_message=str(exc),
            traces=collected_traces,
            tracing=tracing,
            clock=clock,
        )
        return
    except asyncio.CancelledError:
        return
    except Exception as exc:  # noqa: BLE001
        await _finalize_failed_run(
            session_factory=session_factory,
            run_id=run_id,
            error_code=type(exc).__name__,
            error_message=str(exc),
            traces=collected_traces,
            tracing=tracing,
            clock=clock,
        )
        return

    now = clock.now_utc()
    async with session_factory() as session:
        run = (await session.execute(select(Run).where(Run.id == run_id))).scalar_one_or_none()
        if run is None or run.status == "cancelled":
            return

        for tr in collected_traces:
            session.add(CallTrace(run_id=run.id, **tr))

        if isinstance(result, dict) and "__interrupt__" in result:
            int_id, int_payload = _extract_interrupt_info(result)
            run.status = "waiting_interrupt"
            run.interrupt_id = int_id
            run.route = result.get("route") or run.route
            run.revision += 1
            run.output_json = {
                "interrupt_id": int_id,
                "interrupt": int_payload,
                "budget": budget.snapshot(),
            }
            run.tracing_degraded = tracing.degraded
            run.updated_at = now
            await append_run_event(
                session,
                run_id=run.id,
                event_type="run.interrupt",
                payload_json={"interrupt_id": int_id, "interrupt": int_payload},
                now=now,
            )
            await session.commit()
            tracing.enqueue(
                run.id,
                "run.interrupt",
                {"run_id": run.id, "route": run.route, "interrupt_id": int_id},
            )
            return

        # Completed: persist any action_candidates as 10-minute pending_actions snapshots
        actor = (await session.execute(select(User).where(User.id == user_id))).scalar_one()
        pending_action_ids: list[str] = []
        action_cards: list[dict[str, Any]] = []
        for cand in result.get("action_candidates", []):
            act = await create_pending_action(
                session,
                actor=actor,
                action_type=cand["action_type"],
                snapshot_json=cand["snapshot_json"],
                target_type=cand.get("target_type"),
                target_id=cand.get("target_id"),
                expected_version=cand.get("expected_version"),
                run_id=run.id,
                clock=clock,
            )
            pending_action_ids.append(act.id)
            action_cards.append(
                {
                    "action_id": act.id,
                    "action_type": act.action_type,
                    "summary": cand.get("summary", ""),
                    "expires_at": act.expires_at.isoformat(),
                }
            )

        # Re-fetch run in case create_pending_action committed
        run = (await session.execute(select(Run).where(Run.id == run_id))).scalar_one()
        run.status = "completed"
        run.route = result.get("route") or run.route
        run.interrupt_id = None
        run.finished_at = now
        run.updated_at = now
        run.tracing_degraded = tracing.degraded
        run.output_json = {
            "route": run.route,
            "summary": result.get("summary", ""),
            "evidences": result.get("evidences", []),
            "conflicts": result.get("conflicts"),
            "travel_plan": result.get("travel_plan"),
            "pending_action_ids": pending_action_ids,
            "action_cards": action_cards,
            "degraded_flags": result.get("degraded_flags", []),
            "budget": budget.snapshot(),
        }
        await append_run_event(
            session,
            run_id=run.id,
            event_type="run.completed",
            payload_json={
                "route": run.route,
                "pending_action_ids": pending_action_ids,
            },
            now=now,
        )
        await session.commit()

    tracing.enqueue(
        run_id,
        "run.completed",
        {
            "run_id": run_id,
            "route": result.get("route"),
            "action_count": len(pending_action_ids),
            "budget": budget.snapshot(),
        },
    )


async def _finalize_failed_run(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    run_id: str,
    error_code: str,
    error_message: str,
    traces: list[dict[str, Any]],
    tracing: TracingExporter,
    clock: Clock,
) -> None:
    now = clock.now_utc()
    with contextlib.suppress(Exception):
        async with session_factory() as session:
            run = (await session.execute(select(Run).where(Run.id == run_id))).scalar_one_or_none()
            if run is None:
                return
            for tr in traces:
                session.add(CallTrace(run_id=run.id, **tr))
            run.status = "failed"
            run.error_code = error_code[:64]
            run.error_message = error_message
            run.finished_at = now
            run.updated_at = now
            run.tracing_degraded = tracing.degraded
            await append_run_event(
                session,
                run_id=run.id,
                event_type="run.failed",
                payload_json={"error_code": error_code},
                now=now,
            )
            await session.commit()
    tracing.enqueue(run_id, "run.failed", {"run_id": run_id, "error_code": error_code})
