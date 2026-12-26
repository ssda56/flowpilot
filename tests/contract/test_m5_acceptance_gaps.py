"""M5 acceptance gap tests covering T17, T28, T29, T30.

- T17: 10 concurrent identical-key resolve calls return the same receipt & create exactly 1 record;
       reusing the same Idempotency-Key with a different payload returns 409 Conflict.
- T28: Approving a leave request that overlaps a scheduled meeting emits `meeting_reschedule_reminders`.
- T29: Deleting a thread revokes unconfirmed pending action cards while preserving confirmed receipts
       and submitted business requests.
- T30: Non-travel routes (leave, meeting, leave_with_meetings, lookup) execute ZERO Travel MCP calls
       and ZERO Travel Agent LLM calls.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from langgraph.checkpoint.memory import MemorySaver
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend.app.db.checkpoints import CheckpointManager
from backend.app.db.models import Meeting, MeetingParticipant, PendingAction, Request
from backend.app.infrastructure.clock import FrozenClock
from backend.app.integrations.model_gateway import ExecutionBudget, ModelGateway
from backend.app.main import create_app
from backend.app.workflows.oa_graph import WorkflowDeps, build_oa_workflow


async def _login(client: AsyncClient, username: str, password: str) -> str:
    resp = await client.post("/api/session", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return str(resp.json()["csrf_token"])


async def _wait_for_run(
    client: AsyncClient,
    run_id: str,
    target_statuses: set[str],
    timeout_s: float = 45.0,
) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    last: dict[str, Any] = {}
    while loop.time() < deadline:
        r = await client.get(f"/api/runs/{run_id}")
        assert r.status_code == 200, r.text
        last = r.json()
        if last["status"] in target_statuses:
            return last
        await asyncio.sleep(0.1)
    raise AssertionError(f"Run {run_id} did not reach {target_statuses}; last={last}")


async def _drain_run_tasks(app: Any) -> None:
    tasks = list(getattr(app.state, "run_tasks", {}).values())
    for t in tasks:
        if not t.done():
            t.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_t17_ten_concurrent_same_key_idempotency_and_diff_payload_409(
    seeded_test_db: None,
    test_engine: AsyncEngine,
    test_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    clock = FrozenClock(datetime(2027, 5, 1, 2, 0, tzinfo=UTC))
    app = create_app(db_engine=test_engine, clock=clock)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        csrf = await _login(client, "E01", "demo-password-E01")
        act = await client.post(
            "/api/actions",
            headers={"X-CSRF-Token": csrf},
            json={
                "action_type": "leave.submit",
                "snapshot_json": {
                    "start_date": "2027-05-10",
                    "end_date": "2027-05-11",
                    "reason": "T17 并发幂等测试",
                },
            },
        )
        assert act.status_code == 201, act.text
        action_id = act.json()["id"]

        idem_key = "t17-concurrent-10-key"

        async def _call_once() -> Any:
            return await client.post(
                f"/api/actions/{action_id}/resolve",
                headers={"X-CSRF-Token": csrf, "Idempotency-Key": idem_key},
                json={"decision": "confirm"},
            )

        responses = await asyncio.gather(*[_call_once() for _ in range(10)])
        assert all(r.status_code == 200 for r in responses), [
            (r.status_code, r.text) for r in responses
        ]
        request_ids = {r.json()["request_id"] for r in responses}
        assert len(request_ids) == 1

        # Verify exactly 1 Request row exists in DB
        async with test_session_factory() as session:
            cnt = (
                await session.execute(
                    select(func.count(Request.id)).where(Request.employee_id == "E01")
                )
            ).scalar_one()
            assert cnt == 1

        # Same Idempotency-Key with a DIFFERENT action/payload must return 409
        act2 = await client.post(
            "/api/actions",
            headers={"X-CSRF-Token": csrf},
            json={
                "action_type": "leave.submit",
                "snapshot_json": {
                    "start_date": "2027-05-17",
                    "end_date": "2027-05-18",
                    "reason": "T17 异内容冲突测试",
                },
            },
        )
        assert act2.status_code == 201
        conflict_resp = await client.post(
            f"/api/actions/{act2.json()['id']}/resolve",
            headers={"X-CSRF-Token": csrf, "Idempotency-Key": idem_key},
            json={"decision": "confirm"},
        )
        assert conflict_resp.status_code == 409


@pytest.mark.asyncio
async def test_t28_approval_emits_meeting_reschedule_reminders(
    seeded_test_db: None,
    test_engine: AsyncEngine,
    test_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    clock = FrozenClock(datetime(2027, 5, 1, 2, 0, tzinfo=UTC))
    now = clock.now_utc()
    async with test_session_factory() as session:
        mtg = Meeting(
            id="MTG-T28-REMIND",
            title="T28 冲突评审会",
            organizer_id="E01",
            location="线上",
            start_at=datetime(2027, 5, 11, 2, 0, tzinfo=UTC),
            end_at=datetime(2027, 5, 11, 3, 0, tzinfo=UTC),
            status="scheduled",
            version=1,
            created_at=now,
            updated_at=now,
        )
        session.add(mtg)
        await session.flush()
        session.add(MeetingParticipant(meeting_id=mtg.id, user_id="E01"))
        await session.commit()

    app = create_app(db_engine=test_engine, clock=clock)
    async with (
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as e01,
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as m01,
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as h01,
    ):
        c_e01 = await _login(e01, "E01", "demo-password-E01")
        c_m01 = await _login(m01, "M01", "demo-password-M01")
        c_h01 = await _login(h01, "H01", "demo-password-H01")

        # E01 submits leave overlapping MTG-T28-REMIND
        a_sub = await e01.post(
            "/api/actions",
            headers={"X-CSRF-Token": c_e01},
            json={
                "action_type": "leave.submit",
                "snapshot_json": {
                    "start_date": "2027-05-10",
                    "end_date": "2027-05-12",
                    "reason": "T28 年假审批提醒",
                },
            },
        )
        r_sub = await e01.post(
            f"/api/actions/{a_sub.json()['id']}/resolve",
            headers={"X-CSRF-Token": c_e01, "Idempotency-Key": "t28-sub"},
            json={"decision": "confirm"},
        )
        assert r_sub.status_code == 200
        req_id = r_sub.json()["request_id"]

        # M01 L1 approve
        a_m1 = await m01.post(
            "/api/actions",
            headers={"X-CSRF-Token": c_m01},
            json={
                "action_type": "approval.approve",
                "target_type": "request",
                "target_id": req_id,
                "snapshot_json": {"request_id": req_id, "comment": "同意"},
            },
        )
        r_m1 = await m01.post(
            f"/api/actions/{a_m1.json()['id']}/resolve",
            headers={"X-CSRF-Token": c_m01, "Idempotency-Key": "t28-m1"},
            json={"decision": "confirm"},
        )
        assert r_m1.status_code == 200
        assert r_m1.json()["status"] == "pending_hr"

        # H01 L2 final approve -> must include meeting_reschedule_reminders
        a_h1 = await h01.post(
            "/api/actions",
            headers={"X-CSRF-Token": c_h01},
            json={
                "action_type": "approval.approve",
                "target_type": "request",
                "target_id": req_id,
                "snapshot_json": {"request_id": req_id, "comment": "准假"},
            },
        )
        r_h1 = await h01.post(
            f"/api/actions/{a_h1.json()['id']}/resolve",
            headers={"X-CSRF-Token": c_h01, "Idempotency-Key": "t28-h1"},
            json={"decision": "confirm"},
        )
        assert r_h1.status_code == 200
        body = r_h1.json()
        assert body["status"] == "approved"
        reminders = body.get("meeting_reschedule_reminders", [])
        assert len(reminders) == 1
        assert reminders[0]["meeting_id"] == "MTG-T28-REMIND"
        assert reminders[0]["action_hint"] == "meeting.move"


@pytest.mark.asyncio
async def test_t29_delete_thread_revokes_pending_actions_but_preserves_confirmed_receipts(
    seeded_test_db: None,
    test_engine: AsyncEngine,
    test_session_factory: async_sessionmaker[AsyncSession],
    test_checkpoint_manager: CheckpointManager,
) -> None:
    clock = FrozenClock(datetime(2027, 5, 1, 2, 0, tzinfo=UTC))
    now = clock.now_utc()
    async with test_session_factory() as session:
        mtg = Meeting(
            id="MTG-T29-CONF",
            title="T29 待改期会议",
            organizer_id="E01",
            location="线上",
            start_at=datetime(2027, 5, 11, 2, 0, tzinfo=UTC),
            end_at=datetime(2027, 5, 11, 3, 0, tzinfo=UTC),
            status="scheduled",
            version=1,
            created_at=now,
            updated_at=now,
        )
        session.add(mtg)
        await session.flush()
        session.add(MeetingParticipant(meeting_id=mtg.id, user_id="E01"))
        await session.commit()

    app = create_app(
        db_engine=test_engine,
        checkpoint_manager=test_checkpoint_manager,
        model_gateway=ModelGateway(provider="mock"),
        clock=clock,
    )
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            csrf = await _login(client, "E01", "demo-password-E01")
            r_run = await client.post(
                "/api/chat/runs",
                headers={"X-CSRF-Token": csrf},
                json={"message": "我要在 2027-05-10 到 2027-05-12 请年假并处理冲突会议"},
            )
            assert r_run.status_code == 202
            run_id = r_run.json()["run_id"]
            thread_id = r_run.json()["thread_id"]

            detail = await _wait_for_run(client, run_id, {"completed"})
            cards = detail["output_json"]["action_cards"]
            leave_act_id = next(c["action_id"] for c in cards if c["action_type"] == "leave.submit")
            move_act_id = next(c["action_id"] for c in cards if c["action_type"] == "meeting.move")

            # Confirm ONLY leave.submit; leave meeting.move pending
            r_conf = await client.post(
                f"/api/actions/{leave_act_id}/resolve",
                headers={"X-CSRF-Token": csrf, "Idempotency-Key": "t29-leave"},
                json={"decision": "confirm"},
            )
            assert r_conf.status_code == 200
            req_id = r_conf.json()["request_id"]

            # Delete thread -> unconfirmed meeting.move is revoked; confirmed leave receipt survives
            r_del = await client.delete(
                f"/api/threads/{thread_id}",
                headers={"X-CSRF-Token": csrf},
            )
            assert r_del.status_code == 200, r_del.text
            assert r_del.json()["revoked_pending_actions"] == 1
            assert r_del.json()["preserved_confirmed_actions"] == 1

            # Verify DB states
            async with test_session_factory() as session:
                act_leave = (
                    await session.execute(
                        select(PendingAction).where(PendingAction.id == leave_act_id)
                    )
                ).scalar_one()
                act_move = (
                    await session.execute(
                        select(PendingAction).where(PendingAction.id == move_act_id)
                    )
                ).scalar_one()
                req_row = (
                    await session.execute(select(Request).where(Request.id == req_id))
                ).scalar_one()
                assert act_leave.status == "confirmed"
                assert act_leave.result_json is not None
                assert act_move.status == "rejected"
                assert req_row.id == req_id
    finally:
        await _drain_run_tasks(app)


@pytest.mark.asyncio
async def test_t30_non_travel_routes_make_zero_mcp_and_zero_travel_agent_calls(
    seeded_test_db: None,
    test_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    clock = FrozenClock(datetime(2027, 5, 1, 2, 0, tzinfo=UTC))

    class _SentinelMCPGateway:
        calls: int = 0

        async def call_tool(self, *_args: Any, **_kwargs: Any) -> Any:
            self.calls += 1
            raise AssertionError("Travel MCP MUST NOT be called for non-travel routes")

    sentinel = _SentinelMCPGateway()
    prompts = [
        ("leave", "我要在 2027-05-10 到 2027-05-11 请年假"),
        ("leave_with_meetings", "我要在 2027-05-10 到 2027-05-11 请年假并处理冲突会议"),
        ("lookup", "查询我的年假余额"),
        ("meeting", "帮我和 E02 在 2027-05-18 约个会"),
    ]
    for expected_route, prompt in prompts:
        budget = ExecutionBudget()
        deps = WorkflowDeps(
            session_factory=test_session_factory,
            model_gateway=ModelGateway(provider="mock"),
            mcp_gateway=sentinel,  # type: ignore[arg-type]
            retriever=None,
            budget=budget,
            clock=clock,
        )
        graph = build_oa_workflow(deps, checkpointer=MemorySaver())
        res = await graph.ainvoke(
            {
                "run_id": f"T30-{expected_route}",
                "thread_id": f"T30-{expected_route}",
                "user_id": "E01",
                "user_roles": ["employee"],
                "input_text": prompt,
                "agent_mode": "delegated",
                "constraints": {},
            },
            config={"configurable": {"thread_id": f"T30-{expected_route}"}},
        )
        assert res.get("route") == expected_route
        assert budget.mcp_calls_used == 0
        assert budget.travel_llm_used == 0
        assert sentinel.calls == 0
