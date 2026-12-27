from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from typing import Any, Literal

from fastapi import APIRouter, Header, HTTPException, Query, status
from fastapi import Request as FastAPIRequest
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sse_starlette.sse import EventSourceResponse

from backend.app.api.deps import (
    ClockDep,
    CsrfSessionDep,
    CurrentUserDep,
    DbSessionDep,
)
from backend.app.db.models import CallTrace, PendingAction, Run, RunEvent, RunResume, Thread
from backend.app.infrastructure.tracing import TracingExporter
from backend.app.integrations.model_gateway import ModelGateway
from backend.app.services.rbac import get_user_roles
from backend.app.services.runs import append_run_event, execute_run_graph

router = APIRouter(prefix="/api", tags=["chat"])

TERMINAL_OR_PAUSED_STATUSES = frozenset({"waiting_interrupt", "completed", "failed", "cancelled"})


class ChatRunCreateRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    thread_id: str | None = Field(default=None, max_length=64)
    agent_mode: Literal["delegated", "single"] | None = None
    constraints: dict[str, Any] = Field(default_factory=dict)


class RunResumeRequest(BaseModel):
    interrupt_id: str = Field(min_length=1, max_length=64)
    expected_revision: int = Field(ge=1)
    payload: dict[str, Any] | str | int


def _spawn_run_task(app: Any, run_id: str, coro: Any) -> asyncio.Task[None]:
    tasks: dict[str, asyncio.Task[None]] = getattr(app.state, "run_tasks", {})
    app.state.run_tasks = tasks
    task = asyncio.create_task(coro)
    tasks[run_id] = task
    task.add_done_callback(lambda _t: tasks.pop(run_id, None))
    return task


@router.post("/chat/runs", status_code=status.HTTP_202_ACCEPTED)
async def create_chat_run(
    body: ChatRunCreateRequest,
    fastapi_req: FastAPIRequest,
    user_session: CsrfSessionDep,
    db: DbSessionDep,
    clock: ClockDep,
) -> dict[str, Any]:
    actor = user_session.user
    now = clock.now_utc()

    if body.thread_id:
        thread = (
            await db.execute(select(Thread).where(Thread.id == body.thread_id))
        ).scalar_one_or_none()
        if thread is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Thread not found")
        if thread.user_id != actor.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Thread belongs to another user",
            )
    else:
        thread = Thread(
            id=f"THR-{uuid.uuid4().hex[:12].upper()}",
            user_id=actor.id,
            title=body.message[:80],
            revision=1,
            created_at=now,
            updated_at=now,
        )
        db.add(thread)
        await db.flush()

    run_id = f"RUN-{uuid.uuid4().hex[:12].upper()}"
    run = Run(
        id=run_id,
        thread_id=thread.id,
        user_id=actor.id,
        route=None,
        status="queued",
        interrupt_id=None,
        revision=1,
        input_text=body.message,
        output_json=None,
        tracing_degraded=False,
        created_at=now,
        updated_at=now,
    )
    db.add(run)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Thread already has an active run",
        ) from exc

    await append_run_event(
        db,
        run_id=run.id,
        event_type="run.queued",
        payload_json={"thread_id": thread.id},
        now=now,
    )
    roles = sorted(await get_user_roles(db, actor))
    await db.commit()

    app = fastapi_req.app
    app_settings = app.state.settings
    agent_mode = body.agent_mode or app_settings.agent_mode
    model_gw: ModelGateway = getattr(app.state, "model_gateway", None) or ModelGateway(
        app_settings=app_settings
    )
    tracing: TracingExporter = getattr(app.state, "tracing_exporter", None) or TracingExporter(
        app_settings=app_settings
    )

    _spawn_run_task(
        app,
        run.id,
        execute_run_graph(
            run_id=run.id,
            session_factory=app.state.session_factory,
            checkpoint_manager=app.state.checkpoint_manager,
            model_gateway=model_gw,
            mcp_gateway=getattr(app.state, "travel_mcp_gateway", None),
            retriever=getattr(app.state, "policy_retriever", None),
            tracing=tracing,
            clock=clock,
            user_roles=roles,
            agent_mode=agent_mode,
            initial_constraints=body.constraints,
        ),
    )

    return {
        "run_id": run.id,
        "thread_id": thread.id,
        "status": run.status,
        "revision": run.revision,
    }


@router.post("/runs/{run_id}/resume", status_code=status.HTTP_202_ACCEPTED)
async def resume_run(
    run_id: str,
    body: RunResumeRequest,
    fastapi_req: FastAPIRequest,
    user_session: CsrfSessionDep,
    db: DbSessionDep,
    clock: ClockDep,
) -> dict[str, Any]:
    actor = user_session.user
    now = clock.now_utc()

    run = (
        await db.execute(select(Run).where(Run.id == run_id).with_for_update())
    ).scalar_one_or_none()
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found")
    if run.user_id != actor.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Run belongs to another user",
        )
    if run.status != "waiting_interrupt":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Run is not waiting for interrupt (status={run.status})",
        )
    if run.interrupt_id != body.interrupt_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="interrupt_id mismatch",
        )
    if run.revision != body.expected_revision:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"expected_revision mismatch (current={run.revision})",
        )

    resume_row = RunResume(
        run_id=run.id,
        interrupt_id=body.interrupt_id,
        user_id=actor.id,
        expected_revision=body.expected_revision,
        payload_json={"value": body.payload},
        created_at=now,
    )
    db.add(resume_row)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Duplicate resume for this (run_id, interrupt_id)",
        ) from exc

    run.status = "running"
    run.interrupt_id = None
    run.revision += 1
    run.updated_at = now
    await append_run_event(
        db,
        run_id=run.id,
        event_type="run.resumed",
        payload_json={"interrupt_id": body.interrupt_id, "revision": run.revision},
        now=now,
    )
    roles = sorted(await get_user_roles(db, actor))
    await db.commit()

    app = fastapi_req.app
    app_settings = app.state.settings
    model_gw: ModelGateway = getattr(app.state, "model_gateway", None) or ModelGateway(
        app_settings=app_settings
    )
    tracing: TracingExporter = getattr(app.state, "tracing_exporter", None) or TracingExporter(
        app_settings=app_settings
    )

    _spawn_run_task(
        app,
        run.id,
        execute_run_graph(
            run_id=run.id,
            session_factory=app.state.session_factory,
            checkpoint_manager=app.state.checkpoint_manager,
            model_gateway=model_gw,
            mcp_gateway=getattr(app.state, "travel_mcp_gateway", None),
            retriever=getattr(app.state, "policy_retriever", None),
            tracing=tracing,
            clock=clock,
            user_roles=roles,
            agent_mode=app_settings.agent_mode,
            resume_value=body.payload,
        ),
    )

    return {
        "run_id": run.id,
        "status": run.status,
        "revision": run.revision,
    }


@router.get("/runs")
async def list_my_runs(
    user: CurrentUserDep,
    db: DbSessionDep,
) -> dict[str, Any]:
    rows = (
        await db.execute(
            select(Run)
            .where(Run.user_id == user.id)
            .order_by(Run.created_at.desc())
            .limit(30)
        )
    ).scalars().all()
    return {
        "items": [
            {
                "id": r.id,
                "thread_id": r.thread_id,
                "route": r.route,
                "status": r.status,
                "revision": r.revision,
                "input_text": r.input_text,
                "error_code": r.error_code,
                "tracing_degraded": r.tracing_degraded,
                "started_at": r.started_at.isoformat() if r.started_at else None,
                "finished_at": r.finished_at.isoformat() if r.finished_at else None,
                "created_at": r.created_at.isoformat(),
            }
            for r in rows
        ]
    }


@router.get("/threads")
async def list_my_threads(
    user: CurrentUserDep,
    db: DbSessionDep,
) -> dict[str, Any]:
    rows = (
        await db.execute(
            select(Thread)
            .where(Thread.user_id == user.id)
            .order_by(Thread.updated_at.desc())
            .limit(20)
        )
    ).scalars().all()
    return {
        "items": [
            {
                "id": t.id,
                "title": t.title,
                "revision": t.revision,
                "created_at": t.created_at.isoformat(),
                "updated_at": t.updated_at.isoformat(),
            }
            for t in rows
        ]
    }


@router.get("/runs/{run_id}")
async def get_run_detail(
    run_id: str,
    user: CurrentUserDep,
    db: DbSessionDep,
) -> dict[str, Any]:
    run = (await db.execute(select(Run).where(Run.id == run_id))).scalar_one_or_none()
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found")
    if run.user_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Run belongs to another user",
        )

    events = (
        await db.execute(
            select(RunEvent).where(RunEvent.run_id == run.id).order_by(RunEvent.seq.asc())
        )
    ).scalars().all()
    traces = (
        await db.execute(
            select(CallTrace).where(CallTrace.run_id == run.id).order_by(CallTrace.id.asc())
        )
    ).scalars().all()
    actions = (
        await db.execute(
            select(PendingAction)
            .where(PendingAction.run_id == run.id)
            .order_by(PendingAction.created_at.asc())
        )
    ).scalars().all()

    return {
        "id": run.id,
        "thread_id": run.thread_id,
        "user_id": run.user_id,
        "route": run.route,
        "status": run.status,
        "interrupt_id": run.interrupt_id,
        "revision": run.revision,
        "input_text": run.input_text,
        "output_json": run.output_json,
        "error_code": run.error_code,
        "error_message": run.error_message,
        "tracing_degraded": run.tracing_degraded,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "created_at": run.created_at.isoformat(),
        "events": [
            {
                "seq": e.seq,
                "event_type": e.event_type,
                "payload": e.payload_json,
                "created_at": e.created_at.isoformat(),
            }
            for e in events
        ],
        "call_traces": [
            {
                "id": t.id,
                "agent_name": t.agent_name,
                "call_type": t.call_type,
                "target_name": t.target_name,
                "status": t.status,
                "latency_ms": t.latency_ms,
                "input_summary": t.input_summary_json,
                "output_summary": t.output_summary_json,
            }
            for t in traces
        ],
        "pending_action_ids": [a.id for a in actions],
    }


@router.get("/runs/{run_id}/events")
async def stream_run_events(
    run_id: str,
    fastapi_req: FastAPIRequest,
    user: CurrentUserDep,
    db: DbSessionDep,
    after_seq: int = Query(default=0, ge=0, le=2**63 - 1),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
) -> EventSourceResponse:
    run = (await db.execute(select(Run).where(Run.id == run_id))).scalar_one_or_none()
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found")
    if run.user_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Run belongs to another user",
        )

    session_factory = fastapi_req.app.state.session_factory

    async def _event_gen() -> AsyncIterator[dict[str, str]]:
        # A fresh EventSource uses the URL cursor. Native retries can advance it.
        last_seq = after_seq
        if last_event_id and last_event_id.isascii() and last_event_id.isdecimal() and len(last_event_id) <= 19:
            cursor = int(last_event_id)
            if cursor <= 2**63 - 1:
                last_seq = max(last_seq, cursor)
        for _ in range(120):
            async with session_factory() as s:
                # READ COMMITTED: check status before events so a concurrent completion
                # cannot end this stream without delivering the final event.
                cur_status = (
                    await s.execute(select(Run.status).where(Run.id == run_id))
                ).scalar_one_or_none()
                new_events = (
                    await s.execute(
                        select(RunEvent)
                        .where(RunEvent.run_id == run_id, RunEvent.seq > last_seq)
                        .order_by(RunEvent.seq.asc())
                    )
                ).scalars().all()

            for evt in new_events:
                last_seq = evt.seq
                yield {
                    "id": str(evt.seq),
                    "event": evt.event_type,
                    "data": json.dumps(
                        {
                            "seq": evt.seq,
                            "event_type": evt.event_type,
                            "payload": evt.payload_json,
                        },
                        ensure_ascii=False,
                    ),
                }

            if cur_status in TERMINAL_OR_PAUSED_STATUSES or cur_status is None:
                break
            await asyncio.sleep(0.1)

    return EventSourceResponse(_event_gen())


@router.post("/runs/{run_id}/cancel")
async def cancel_run(
    run_id: str,
    fastapi_req: FastAPIRequest,
    user_session: CsrfSessionDep,
    db: DbSessionDep,
    clock: ClockDep,
) -> dict[str, Any]:
    actor = user_session.user
    now = clock.now_utc()

    run = (
        await db.execute(select(Run).where(Run.id == run_id).with_for_update())
    ).scalar_one_or_none()
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found")
    if run.user_id != actor.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Run belongs to another user",
        )
    if run.status in ("completed", "failed", "cancelled"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot cancel run in terminal status {run.status}",
        )

    tasks: dict[str, asyncio.Task[None]] = getattr(fastapi_req.app.state, "run_tasks", {})
    task = tasks.get(run.id)
    if task is not None and not task.done():
        task.cancel()

    run.status = "cancelled"
    run.interrupt_id = None
    run.finished_at = now
    run.updated_at = now
    await append_run_event(
        db,
        run_id=run.id,
        event_type="run.cancelled",
        payload_json={"cancelled_by": actor.id},
        now=now,
    )
    await db.commit()
    return {"run_id": run.id, "status": run.status}


@router.get("/threads/{thread_id}")
async def get_thread(
    thread_id: str,
    user: CurrentUserDep,
    db: DbSessionDep,
) -> dict[str, Any]:
    thread = (
        await db.execute(select(Thread).where(Thread.id == thread_id))
    ).scalar_one_or_none()
    if thread is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Thread not found")
    if thread.user_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Thread belongs to another user",
        )

    runs = (
        await db.execute(
            select(Run).where(Run.thread_id == thread.id).order_by(Run.created_at.asc())
        )
    ).scalars().all()

    return {
        "id": thread.id,
        "user_id": thread.user_id,
        "title": thread.title,
        "revision": thread.revision,
        "created_at": thread.created_at.isoformat(),
        "runs": [
            {
                "id": r.id,
                "route": r.route,
                "status": r.status,
                "revision": r.revision,
                "input_text": r.input_text,
                "created_at": r.created_at.isoformat(),
            }
            for r in runs
        ],
    }


@router.delete("/threads/{thread_id}")
async def delete_thread(
    thread_id: str,
    user_session: CsrfSessionDep,
    db: DbSessionDep,
    clock: ClockDep,
) -> dict[str, Any]:
    thread = (
        await db.execute(select(Thread).where(Thread.id == thread_id).with_for_update())
    ).scalar_one_or_none()
    if thread is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Thread not found")
    if thread.user_id != user_session.user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Thread belongs to another user",
        )

    active_run = (
        await db.execute(
            select(Run).where(Run.thread_id == thread.id, Run.active_slot == 1).limit(1)
        )
    ).scalar_one_or_none()
    if active_run is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot delete thread while a run is active",
        )

    # T29: Revoke unconfirmed pending action cards for this thread while preserving
    # already-confirmed action receipts and business records.
    now = clock.now_utc()
    run_ids = list(
        (await db.execute(select(Run.id).where(Run.thread_id == thread.id))).scalars().all()
    )
    revoked_pending_count = 0
    preserved_confirmed_count = 0
    if run_ids:
        linked_actions = (
            await db.execute(
                select(PendingAction).where(PendingAction.run_id.in_(run_ids)).with_for_update()
            )
        ).scalars().all()
        for act in linked_actions:
            if act.status == "pending":
                act.status = "rejected"
                act.resolved_at = now
                act.updated_at = now
                revoked_pending_count += 1
            elif act.status == "confirmed":
                preserved_confirmed_count += 1
            act.run_id = None

    await db.delete(thread)
    await db.commit()
    return {
        "status": "deleted",
        "thread_id": thread_id,
        "revoked_pending_actions": revoked_pending_count,
        "preserved_confirmed_actions": preserved_confirmed_count,
    }
