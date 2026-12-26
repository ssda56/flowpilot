from __future__ import annotations

from datetime import UTC, datetime

import httpx
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend.app.db.checkpoints import CheckpointManager
from backend.app.db.models import HrScope, User, UserRole
from backend.app.infrastructure.clock import BIZ_TZ, FrozenClock
from backend.app.infrastructure.security import CSRF_HEADER_NAME
from backend.app.main import create_app


async def _login(client: httpx.AsyncClient, username: str) -> str:
    resp = await client.post(
        "/api/session",
        json={"username": username, "password": f"demo-password-{username}"},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["csrf_token"]


async def _create_and_resolve(
    client: httpx.AsyncClient,
    csrf: str,
    *,
    action_type: str,
    snapshot_json: dict[str, object],
    idem_key: str,
    target_type: str | None = None,
    target_id: str | None = None,
    expected_version: int | None = None,
    decision: str = "confirm",
) -> tuple[httpx.Response, str]:
    create_resp = await client.post(
        "/api/actions",
        headers={CSRF_HEADER_NAME: csrf},
        json={
            "action_type": action_type,
            "snapshot_json": snapshot_json,
            "target_type": target_type,
            "target_id": target_id,
            "expected_version": expected_version,
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    action_id = create_resp.json()["id"]
    resolve_resp = await client.post(
        f"/api/actions/{action_id}/resolve",
        headers={CSRF_HEADER_NAME: csrf, "Idempotency-Key": idem_key},
        json={"decision": decision},
    )
    return resolve_resp, action_id


async def test_leave_two_level_approval_jurisdiction_and_multi_role_t02_t06_t24(
    seeded_test_db: None,
    test_engine: AsyncEngine,
    test_session_factory: async_sessionmaker[AsyncSession],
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

    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as e01,
        httpx.AsyncClient(transport=transport, base_url="http://test") as m01,
        httpx.AsyncClient(transport=transport, base_url="http://test") as m02,
        httpx.AsyncClient(transport=transport, base_url="http://test") as h01,
    ):
        csrf_e01 = await _login(e01, "E01")
        csrf_m01 = await _login(m01, "M01")
        csrf_m02 = await _login(m02, "M02")
        csrf_h01 = await _login(h01, "H01")

        # Initial balance for E01: 10 total, 0 used, 0 pending
        bal0 = (await e01.get("/api/me/leave-balance?year=2027")).json()
        assert bal0["total_days"] == 10
        assert bal0["remaining_days"] == 10

        # Submit 2-day leave (2027-03-08 Mon ~ 2027-03-09 Tue)
        res, _ = await _create_and_resolve(
            e01,
            csrf_e01,
            action_type="leave.submit",
            snapshot_json={"start_date": "2027-03-08", "end_date": "2027-03-09", "reason": "休假"},
            idem_key="idem-leave-1",
        )
        assert res.status_code == 200, res.text
        req_id = res.json()["request_id"]
        assert res.json()["status"] == "pending_manager"
        assert res.json()["workdays"] == 2

        # Balance now has 2 pending_days
        bal1 = (await e01.get("/api/me/leave-balance?year=2027")).json()
        assert bal1["pending_days"] == 2
        assert bal1["remaining_days"] == 8

        # M02 (Sales manager) cannot see or approve E01 (R&D)
        assert (await m02.get(f"/api/requests/{req_id}")).status_code == 403
        bad_approve, _ = await _create_and_resolve(
            m02,
            csrf_m02,
            action_type="approval.approve",
            target_type="request",
            target_id=req_id,
            snapshot_json={"request_id": req_id},
            idem_key="idem-m02-bad",
        )
        assert bad_approve.status_code == 403

        # M01 sees request in /api/approvals/pending and approves L1 -> pending_hr
        pending_m01 = (await m01.get("/api/approvals/pending")).json()["items"]
        assert any(item["id"] == req_id for item in pending_m01)

        l1_res, _ = await _create_and_resolve(
            m01,
            csrf_m01,
            action_type="approval.approve",
            target_type="request",
            target_id=req_id,
            snapshot_json={"request_id": req_id, "comment": "同意"},
            idem_key="idem-m01-l1",
        )
        assert l1_res.status_code == 200
        assert l1_res.json()["status"] == "pending_hr"

        # H01 approves L2 -> approved, pending_days -> used_days
        l2_res, _ = await _create_and_resolve(
            h01,
            csrf_h01,
            action_type="approval.approve",
            target_type="request",
            target_id=req_id,
            snapshot_json={"request_id": req_id, "comment": "HR通过"},
            idem_key="idem-h01-l2",
        )
        assert l2_res.status_code == 200
        assert l2_res.json()["status"] == "approved"

        bal2 = (await e01.get("/api/me/leave-balance?year=2027")).json()
        assert bal2["used_days"] == 2
        assert bal2["pending_days"] == 0
        assert bal2["remaining_days"] == 8

        # T04/T24: Grant M01 stacked HR role + D_RD HR scope -> M01 can approve both L1 & L2 for E01
        async with test_session_factory() as session:
            now = clock.now_utc()
            session.add(UserRole(user_id="M01", role_code="hr", created_at=now))
            session.add(HrScope(user_id="M01", department_id="D_RD", created_at=now))
            await session.commit()

        scope_m01 = (await m01.get("/api/me/approver-scope")).json()
        assert set(scope_m01["roles"]) >= {"manager", "hr"}
        assert scope_m01["can_approve_leave_l1"] is True
        assert scope_m01["can_approve_leave_l2"] is True

        res2, _ = await _create_and_resolve(
            e01,
            csrf_e01,
            action_type="leave.submit",
            snapshot_json={"start_date": "2027-03-15", "end_date": "2027-03-15", "reason": "双角色测试"},
            idem_key="idem-leave-2",
        )
        req2_id = res2.json()["request_id"]
        r_l1, _ = await _create_and_resolve(
            m01,
            csrf_m01,
            action_type="approval.approve",
            target_type="request",
            target_id=req2_id,
            snapshot_json={"request_id": req2_id},
            idem_key="idem-m01-dual-l1",
        )
        assert r_l1.json()["status"] == "pending_hr"
        r_l2, _ = await _create_and_resolve(
            m01,
            csrf_m01,
            action_type="approval.approve",
            target_type="request",
            target_id=req2_id,
            snapshot_json={"request_id": req2_id},
            idem_key="idem-m01-dual-l2",
        )
        assert r_l2.json()["status"] == "approved"

        # Withdraw releases pending_days
        res3, _ = await _create_and_resolve(
            e01,
            csrf_e01,
            action_type="leave.submit",
            snapshot_json={"start_date": "2027-03-22", "end_date": "2027-03-23", "reason": "撤回测试"},
            idem_key="idem-leave-3",
        )
        req3_id = res3.json()["request_id"]
        assert (await e01.get("/api/me/leave-balance?year=2027")).json()["pending_days"] == 2
        w_res, _ = await _create_and_resolve(
            e01,
            csrf_e01,
            action_type="request.withdraw",
            target_type="request",
            target_id=req3_id,
            snapshot_json={"request_id": req3_id},
            idem_key="idem-withdraw-3",
        )
        assert w_res.status_code == 200
        assert w_res.json()["status"] == "withdrawn"
        assert (await e01.get("/api/me/leave-balance?year=2027")).json()["pending_days"] == 0


async def test_trip_preview_submit_meetings_reschedule_drafts_and_privacy_t07_t17(
    seeded_test_db: None,
    test_engine: AsyncEngine,
    test_checkpoint_manager: CheckpointManager,
) -> None:
    clock = FrozenClock(datetime(2027, 3, 1, 0, 30, 0, tzinfo=UTC))
    app = create_app(
        db_engine=test_engine,
        checkpoint_manager=test_checkpoint_manager,
        clock=clock,
        use_test_db=True,
    )
    transport = httpx.ASGITransport(app=app)

    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as e01,
        httpx.AsyncClient(transport=transport, base_url="http://test") as e02,
        httpx.AsyncClient(transport=transport, base_url="http://test") as m01,
    ):
        csrf_e01 = await _login(e01, "E01")
        csrf_e02 = await _login(e02, "E02")
        csrf_m01 = await _login(m01, "M01")

        # 1. Trip preview (pure read-only, hotel cap WARN + arrival late risk WARN)
        prev = await e01.post(
            "/api/trips/preview",
            json={
                "start_date": "2027-03-10",
                "end_date": "2027-03-11",
                "departure_city": "北京",
                "destination_city": "上海",
                "hotel_nights": 1,
                "hotel_unit_price": "650.00",
                "cost_items": [{"name": "高铁", "amount": "1106.00"}],
                "transport_arrival_at": "2027-03-10T10:00:00+08:00",
                "transport_return_at": "2027-03-11T18:00:00+08:00",
                "destination_meeting_start_at": "2027-03-10T11:00:00+08:00",
                "commute_minutes": 40,
            },
        )
        assert prev.status_code == 200, prev.text
        p_body = prev.json()
        assert p_body["costs"]["grand_total"] == "2116.00"
        assert p_body["arrival_check"]["is_late_risk"] is True
        assert p_body["conflicts"]["decision"] == "WARN"

        # 2. Trip submit + single-level manager approval -> approved
        trip_res, _ = await _create_and_resolve(
            e01,
            csrf_e01,
            action_type="trip.submit",
            snapshot_json={
                "start_date": "2027-03-10",
                "end_date": "2027-03-11",
                "departure_city": "北京",
                "destination_city": "上海",
                "hotel_nights": 1,
                "hotel_unit_price": "550.00",
                "cost_items": [{"name": "高铁", "amount": "1106.00"}],
                "reason": "客户现场方案评审",
            },
            idem_key="idem-trip-1",
        )
        assert trip_res.status_code == 200
        trip_id = trip_res.json()["request_id"]
        trip_app, _ = await _create_and_resolve(
            m01,
            csrf_m01,
            action_type="approval.approve",
            target_type="request",
            target_id=trip_id,
            snapshot_json={"request_id": trip_id},
            idem_key="idem-trip-m01",
        )
        assert trip_app.status_code == 200
        assert trip_app.json()["status"] == "approved"

        # 3. Calendar privacy: E02 querying E01 sees busy_only, no private title/reason
        cal_other = (
            await e02.get("/api/calendar/events?start_date=2027-03-10&end_date=2027-03-11&user_id=E01")
        ).json()
        assert cal_other["visibility"] == "busy_only"
        assert len(cal_other["events"]) == 1
        assert cal_other["events"][0]["title"] == "忙碌"
        assert cal_other["events"][0]["id"] is None

        # 4. Find common slots + create meeting + non-organizer move denied + reschedule accept
        slots_resp = await e01.post(
            "/api/calendar/slots",
            json={
                "participant_ids": ["E01", "E02"],
                "start_date": "2027-03-02",
                "end_date": "2027-03-02",
                "duration_minutes": 60,
            },
        )
        assert slots_resp.status_code == 200
        slots = slots_resp.json()["slots"]
        assert len(slots) == 3

        mtg_res, _ = await _create_and_resolve(
            e01,
            csrf_e01,
            action_type="meeting.create",
            snapshot_json={
                "title": "项目同步会",
                "start_at": slots[0]["start_at"],
                "end_at": slots[0]["end_at"],
                "participant_ids": ["E01", "E02"],
            },
            idem_key="idem-mtg-1",
        )
        assert mtg_res.status_code == 200
        mtg_id = mtg_res.json()["meeting_id"]

        # E02 cannot directly move E01's meeting (403)
        bad_move, _ = await _create_and_resolve(
            e02,
            csrf_e02,
            action_type="meeting.move",
            target_type="meeting",
            target_id=mtg_id,
            snapshot_json={
                "meeting_id": mtg_id,
                "start_at": slots[1]["start_at"],
                "end_at": slots[1]["end_at"],
            },
            idem_key="idem-bad-move",
        )
        assert bad_move.status_code == 403

        # E02 submits reschedule.request -> E01 sees it in /api/inbox -> accepts
        rr_res, _ = await _create_and_resolve(
            e02,
            csrf_e02,
            action_type="reschedule.request",
            target_type="meeting",
            target_id=mtg_id,
            snapshot_json={
                "meeting_id": mtg_id,
                "proposed_start_at": slots[1]["start_at"],
                "proposed_end_at": slots[1]["end_at"],
                "reason": "临时冲突",
            },
            idem_key="idem-rr-1",
        )
        assert rr_res.status_code == 200
        rr_id = rr_res.json()["reschedule_request_id"]

        inbox_e01 = (await e01.get("/api/inbox")).json()
        assert any(item["id"] == rr_id for item in inbox_e01["pending_reschedule_requests"])

        acc_res, _ = await _create_and_resolve(
            e01,
            csrf_e01,
            action_type="reschedule.accept",
            target_type="reschedule_request",
            target_id=rr_id,
            snapshot_json={"reschedule_request_id": rr_id},
            idem_key="idem-rr-acc",
        )
        assert acc_res.status_code == 200
        assert acc_res.json()["status"] == "accepted"

        # 5. Drafts CRUD + optimistic lock + ownership
        drf = await e01.post(
            "/api/drafts",
            headers={CSRF_HEADER_NAME: csrf_e01},
            json={"draft_type": "leave", "payload_json": {"start_date": "2027-04-01"}},
        )
        assert drf.status_code == 201
        draft_id = drf.json()["id"]
        assert (await e02.get(f"/api/drafts/{draft_id}")).status_code == 403

        patch_ok = await e01.patch(
            f"/api/drafts/{draft_id}",
            headers={CSRF_HEADER_NAME: csrf_e01},
            json={"payload_json": {"start_date": "2027-04-02"}, "expected_version": 1},
        )
        assert patch_ok.status_code == 200
        assert patch_ok.json()["version"] == 2

        patch_stale = await e01.patch(
            f"/api/drafts/{draft_id}",
            headers={CSRF_HEADER_NAME: csrf_e01},
            json={"payload_json": {"start_date": "2027-04-03"}, "expected_version": 1},
        )
        assert patch_stale.status_code == 409


async def test_idempotency_expiry_and_blocked_recovery_termination_t23_t26_t33_t36(
    seeded_test_db: None,
    test_engine: AsyncEngine,
    test_session_factory: async_sessionmaker[AsyncSession],
    test_checkpoint_manager: CheckpointManager,
) -> None:
    clock = FrozenClock(datetime(2027, 3, 1, 2, 0, 0, tzinfo=UTC))
    app = create_app(
        db_engine=test_engine,
        checkpoint_manager=test_checkpoint_manager,
        clock=clock,
        use_test_db=True,
    )
    transport = httpx.ASGITransport(app=app)

    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as e01,
        httpx.AsyncClient(transport=transport, base_url="http://test") as h01,
    ):
        csrf_e01 = await _login(e01, "E01")
        csrf_h01 = await _login(h01, "H01")

        # 1. Idempotency: same key + same payload -> replay; same key + diff payload -> 409
        snap = {"start_date": "2027-03-04", "end_date": "2027-03-04", "reason": "幂等测试"}
        r1, act_id = await _create_and_resolve(
            e01,
            csrf_e01,
            action_type="leave.submit",
            snapshot_json=snap,
            idem_key="idem-key-fixed",
        )
        assert r1.status_code == 200

        # Replay on same action_id with same key -> returns exact same receipt
        r1_replay = await e01.post(
            f"/api/actions/{act_id}/resolve",
            headers={CSRF_HEADER_NAME: csrf_e01, "Idempotency-Key": "idem-key-fixed"},
            json={"decision": "confirm"},
        )
        assert r1_replay.status_code == 200
        assert r1_replay.json()["request_id"] == r1.json()["request_id"]

        # New action with DIFFERENT payload reusing same Idempotency-Key -> 409
        r_conflict, _ = await _create_and_resolve(
            e01,
            csrf_e01,
            action_type="leave.submit",
            snapshot_json={"start_date": "2027-03-05", "end_date": "2027-03-05", "reason": "异内容"},
            idem_key="idem-key-fixed",
        )
        assert r_conflict.status_code == 409

        # 2. Expired action (>10 minutes) -> 410 Gone
        act_exp = await e01.post(
            "/api/actions",
            headers={CSRF_HEADER_NAME: csrf_e01},
            json={
                "action_type": "leave.submit",
                "snapshot_json": {"start_date": "2027-03-18", "end_date": "2027-03-18"},
            },
        )
        exp_id = act_exp.json()["id"]
        clock.advance(seconds=601)
        r_exp = await e01.post(
            f"/api/actions/{exp_id}/resolve",
            headers={CSRF_HEADER_NAME: csrf_e01, "Idempotency-Key": "idem-expired"},
            json={"decision": "confirm"},
        )
        assert r_exp.status_code == 410

        # 3. §2.7 Blocked request: disable M01 -> E01 submits leave -> blocked(approver_inactive)
        async with test_session_factory() as session:
            await session.execute(update(User).where(User.id == "M01").values(is_active=False))
            await session.commit()

        blk_res, _ = await _create_and_resolve(
            e01,
            csrf_e01,
            action_type="leave.submit",
            snapshot_json={"start_date": "2027-03-24", "end_date": "2027-03-25", "reason": "阻塞测试"},
            idem_key="idem-blocked-1",
        )
        assert blk_res.status_code == 200
        blk_req_id = blk_res.json()["request_id"]
        assert blk_res.json()["processing_status"] == "blocked"
        assert blk_res.json()["blocked_reason"] == "approver_inactive"

        # Re-enable M01 -> H01 recovers blocked request -> processing_status becomes normal
        async with test_session_factory() as session:
            await session.execute(update(User).where(User.id == "M01").values(is_active=True))
            await session.commit()

        rec_resp = await h01.post(
            f"/api/requests/{blk_req_id}/recover",
            headers={CSRF_HEADER_NAME: csrf_h01},
        )
        assert rec_resp.status_code == 200
        assert rec_resp.json()["recovered"] is True
        assert rec_resp.json()["processing_status"] == "normal"

        # 4. Maintenance termination of blocked request releases pending_days
        async with test_session_factory() as session:
            await session.execute(update(User).where(User.id == "M01").values(is_active=False))
            await session.commit()

        blk2_res, _ = await _create_and_resolve(
            e01,
            csrf_e01,
            action_type="leave.submit",
            snapshot_json={"start_date": "2027-03-29", "end_date": "2027-03-30", "reason": "终止测试"},
            idem_key="idem-blocked-2",
        )
        blk2_id = blk2_res.json()["request_id"]
        bal_before = (await e01.get("/api/me/leave-balance?year=2027")).json()["pending_days"]

        term_resp = await h01.post(
            f"/api/requests/{blk2_id}/terminate",
            headers={CSRF_HEADER_NAME: csrf_h01},
            json={"reason_note": "主管长期停用，人工终止"},
        )
        assert term_resp.status_code == 200
        assert term_resp.json()["processing_status"] == "terminated"
        assert term_resp.json()["status"] == "cancelled"
        assert term_resp.json()["released_pending_days"] == 2

        bal_after = (await e01.get("/api/me/leave-balance?year=2027")).json()["pending_days"]
        assert bal_after == bal_before - 2

        # Verify timezone constant used
        assert datetime(2027, 3, 1, 9, 0, tzinfo=BIZ_TZ).utcoffset() is not None
