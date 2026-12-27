from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from backend.app.db.checkpoints import CheckpointManager
from backend.app.infrastructure.clock import BIZ_TZ, FrozenClock
from backend.app.infrastructure.security import CSRF_HEADER_NAME
from backend.app.integrations.travel_mcp_client import TravelMCPGateway
from backend.app.main import create_app


async def _login(client: httpx.AsyncClient, username: str) -> str:
    resp = await client.post(
        "/api/session",
        json={"username": username, "password": f"demo-password-{username}"},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["csrf_token"]


async def _wait_for_run(
    client: httpx.AsyncClient,
    run_id: str,
    *,
    targets: set[str] = frozenset({"completed", "waiting_interrupt", "failed", "cancelled"}),
    timeout: float = 45.0,
) -> dict[str, object]:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        r = await client.get(f"/api/runs/{run_id}")
        assert r.status_code == 200, r.text
        data = r.json()
        if data["status"] in targets:
            return data
        await asyncio.sleep(0.1)
    raise AssertionError(f"Run {run_id} did not reach {targets} within {timeout}s")


async def _drain_run_tasks(app: object) -> None:
    tasks = list(getattr(app.state, "run_tasks", {}).values())  # type: ignore[attr-defined]
    for task in tasks:
        if not task.done():
            task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def test_chat_runs_leave_with_meetings_and_action_confirm_t01_t13(
    seeded_test_db: None,
    test_engine: AsyncEngine,
    test_checkpoint_manager: CheckpointManager,
) -> None:
    clock = FrozenClock(datetime(2027, 3, 1, 1, 0, 0, tzinfo=UTC))
    app = create_app(
        db_engine=test_engine,
        checkpoint_manager=test_checkpoint_manager,
        clock=clock,
        use_test_db=True,
    )
    transport = httpx.ASGITransport(app=app)

    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as e01:
            csrf = await _login(e01, "E01")

            # Pre-create a conflicting meeting on 2027-03-08 10:00-11:00 Asia/Shanghai
            act_mtg = await e01.post(
                "/api/actions",
                headers={CSRF_HEADER_NAME: csrf},
                json={
                    "action_type": "meeting.create",
                    "snapshot_json": {
                        "title": "周一例会",
                        "start_at": datetime(2027, 3, 8, 10, 0, tzinfo=BIZ_TZ).isoformat(),
                        "end_at": datetime(2027, 3, 8, 11, 0, tzinfo=BIZ_TZ).isoformat(),
                        "participant_ids": ["E01"],
                    },
                },
            )
            assert act_mtg.status_code == 201
            res_mtg = await e01.post(
                f"/api/actions/{act_mtg.json()['id']}/resolve",
                headers={CSRF_HEADER_NAME: csrf, "Idempotency-Key": "m3-pre-mtg"},
                json={"decision": "confirm"},
            )
            assert res_mtg.status_code == 200

            # Submit chat run for leave_with_meetings
            run_resp = await e01.post(
                "/api/chat/runs",
                headers={CSRF_HEADER_NAME: csrf},
                json={"message": "我要请 2027-03-08 年假并协调冲突会议"},
            )
            assert run_resp.status_code == 202, run_resp.text
            run_id = run_resp.json()["run_id"]

            detail = await _wait_for_run(e01, run_id)
            assert detail["status"] == "completed", detail
            assert detail["route"] == "leave_with_meetings"
            assert len(detail["call_traces"]) >= 1
            assert len(detail["pending_action_ids"]) == 2

            # Graph did NOT write any leave request directly; confirming action via /resolve does
            assert len((await e01.get("/api/requests")).json()["items"]) == 0
            cards = detail["output_json"]["action_cards"]
            leave_card = next(c for c in cards if c["action_type"] == "leave.submit")
            leave_act_id = leave_card["action_id"]
            confirm_resp = await e01.post(
                f"/api/actions/{leave_act_id}/resolve",
                headers={CSRF_HEADER_NAME: csrf, "Idempotency-Key": "m3-confirm-leave"},
                json={"decision": "confirm"},
            )
            assert confirm_resp.status_code == 200
            assert confirm_resp.json()["status"] == "pending_manager"
            assert len((await e01.get("/api/requests")).json()["items"]) == 1
    finally:
        await _drain_run_tasks(app)


async def test_chat_runs_trip_delegated_and_single_modes_t18(
    seeded_test_db: None,
    test_engine: AsyncEngine,
    test_checkpoint_manager: CheckpointManager,
) -> None:
    clock = FrozenClock(datetime(2027, 3, 1, 1, 0, 0, tzinfo=UTC))
    mcp_gw = TravelMCPGateway(mode="replay")
    app = create_app(
        db_engine=test_engine,
        checkpoint_manager=test_checkpoint_manager,
        travel_mcp_gateway=mcp_gw,
        clock=clock,
        use_test_db=True,
    )
    transport = httpx.ASGITransport(app=app)

    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as e01:
            csrf = await _login(e01, "E01")

            # 1. Delegated mode (Office -> TravelAgent -> Travel MCP)
            r_del = await e01.post(
                "/api/chat/runs",
                headers={CSRF_HEADER_NAME: csrf},
                json={
                    "message": "2027-03-10 到 2027-03-11 去上海出差见客户",
                    "agent_mode": "delegated",
                },
            )
            assert r_del.status_code == 202
            del_detail = await _wait_for_run(e01, r_del.json()["run_id"])
            assert del_detail["status"] == "completed", del_detail
            assert del_detail["route"] == "trip"
            assert del_detail["output_json"]["travel_plan"]["commute_minutes"] == 48
            assert any(t["agent_name"] == "travel" for t in del_detail["call_traces"])
            assert len(del_detail["pending_action_ids"]) == 1

            # 2. Single-agent mode parity (for Experiment 1)
            r_sin = await e01.post(
                "/api/chat/runs",
                headers={CSRF_HEADER_NAME: csrf},
                json={
                    "message": "2027-03-10 到 2027-03-11 去上海出差见客户",
                    "agent_mode": "single",
                },
            )
            assert r_sin.status_code == 202
            sin_detail = await _wait_for_run(e01, r_sin.json()["run_id"])
            assert sin_detail["status"] == "completed", sin_detail
            assert sin_detail["route"] == "trip"
            assert len(sin_detail["pending_action_ids"]) == 1
    finally:
        await _drain_run_tasks(app)
        await mcp_gw.close()


async def test_interrupt_resume_dedup_sse_active_slot_cancel_and_threads_t27_t32(
    seeded_test_db: None,
    test_engine: AsyncEngine,
    test_checkpoint_manager: CheckpointManager,
) -> None:
    clock = FrozenClock(datetime(2027, 3, 1, 1, 0, 0, tzinfo=UTC))
    app = create_app(
        db_engine=test_engine,
        checkpoint_manager=test_checkpoint_manager,
        clock=clock,
        use_test_db=True,
    )
    transport = httpx.ASGITransport(app=app)

    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as e01:
            csrf = await _login(e01, "E01")

            # 1. Meeting scheduling hits interrupt() for slot selection
            r1 = await e01.post(
                "/api/chat/runs",
                headers={CSRF_HEADER_NAME: csrf},
                json={"message": "帮我和 E02 在 2027-03-02 约个会"},
            )
            assert r1.status_code == 202
            run_id = r1.json()["run_id"]
            thread_id = r1.json()["thread_id"]

            paused = await _wait_for_run(e01, run_id, targets={"waiting_interrupt"})
            assert paused["route"] == "meeting"
            interrupt_id = paused["interrupt_id"]
            revision = paused["revision"]
            assert interrupt_id is not None

            # 2. runs.active_slot prevents 2nd active run on same thread (409)
            r_dup = await e01.post(
                "/api/chat/runs",
                headers={CSRF_HEADER_NAME: csrf},
                json={"message": "再发一个", "thread_id": thread_id},
            )
            assert r_dup.status_code == 409

            # 3. Cannot delete thread with active run (409)
            assert (
                await e01.delete(f"/api/threads/{thread_id}", headers={CSRF_HEADER_NAME: csrf})
            ).status_code == 409

            # 4. Resume validation: wrong interrupt_id / stale revision -> 409
            bad_int = await e01.post(
                f"/api/runs/{run_id}/resume",
                headers={CSRF_HEADER_NAME: csrf},
                json={"interrupt_id": "WRONG", "expected_revision": revision, "payload": {"slot_index": 0}},
            )
            assert bad_int.status_code == 409
            bad_rev = await e01.post(
                f"/api/runs/{run_id}/resume",
                headers={CSRF_HEADER_NAME: csrf},
                json={"interrupt_id": interrupt_id, "expected_revision": revision + 99, "payload": {"slot_index": 0}},
            )
            assert bad_rev.status_code == 409

            # 5. Valid resume -> completes with meeting.create pending_action
            ok_res = await e01.post(
                f"/api/runs/{run_id}/resume",
                headers={CSRF_HEADER_NAME: csrf},
                json={"interrupt_id": interrupt_id, "expected_revision": revision, "payload": {"slot_index": 0}},
            )
            assert ok_res.status_code == 202

            done = await _wait_for_run(e01, run_id, targets={"completed"})
            assert len(done["pending_action_ids"]) == 1

            # Duplicate resume with same (run_id, interrupt_id) rejected (409)
            dup_res = await e01.post(
                f"/api/runs/{run_id}/resume",
                headers={CSRF_HEADER_NAME: csrf},
                json={"interrupt_id": interrupt_id, "expected_revision": revision, "payload": {"slot_index": 0}},
            )
            assert dup_res.status_code == 409

            # 6. SSE events stream contains persisted lifecycle events
            sse_resp = await e01.get(f"/api/runs/{run_id}/events")
            assert sse_resp.status_code == 200
            assert "text/event-stream" in sse_resp.headers.get("content-type", "")
            assert "run.queued" in sse_resp.text
            assert "run.interrupt" in sse_resp.text
            pause_seq = paused["events"][-1]["seq"]
            for params, headers in [
                ({"after_seq": pause_seq}, {}),
                ({"after_seq": 0}, {"Last-Event-ID": str(pause_seq)}),
            ]:
                tail = await e01.get(f"/api/runs/{run_id}/events", params=params, headers=headers)
                assert tail.status_code == 200
                assert "run.interrupt" not in tail.text
                assert "run.resumed" in tail.text
                assert "run.completed" in tail.text
            invalid = await e01.get(f"/api/runs/{run_id}/events?after_seq=-1")
            assert invalid.status_code == 422
            assert "run.completed" in sse_resp.text

            # 7. Unsupported route returns polite refusal with zero action cards
            r_unsup = await e01.post(
                "/api/chat/runs",
                headers={CSRF_HEADER_NAME: csrf},
                json={"message": "帮我请半天假并订机票", "thread_id": thread_id},
            )
            assert r_unsup.status_code == 202
            unsup_done = await _wait_for_run(e01, r_unsup.json()["run_id"])
            assert unsup_done["route"] == "unsupported"
            assert unsup_done["pending_action_ids"] == []

            # 8. Cancel an interrupted clarify run -> releases active_slot -> thread deletable
            r_clar = await e01.post(
                "/api/chat/runs",
                headers={CSRF_HEADER_NAME: csrf},
                json={"message": "我想请年假", "thread_id": thread_id},
            )
            assert r_clar.status_code == 202
            clar_id = r_clar.json()["run_id"]
            await _wait_for_run(e01, clar_id, targets={"waiting_interrupt"})

            cancel_resp = await e01.post(
                f"/api/runs/{clar_id}/cancel",
                headers={CSRF_HEADER_NAME: csrf},
            )
            assert cancel_resp.status_code == 200
            assert cancel_resp.json()["status"] == "cancelled"

            # GET & DELETE thread succeed now
            thr_get = await e01.get(f"/api/threads/{thread_id}")
            assert thr_get.status_code == 200
            assert len(thr_get.json()["runs"]) == 3

            thr_del = await e01.delete(f"/api/threads/{thread_id}", headers={CSRF_HEADER_NAME: csrf})
            assert thr_del.status_code == 200
    finally:
        await _drain_run_tasks(app)
