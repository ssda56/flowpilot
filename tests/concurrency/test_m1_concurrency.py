from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.db.models import LeaveBalance, Meeting, Request, User
from backend.app.infrastructure.clock import BIZ_TZ, FrozenClock
from backend.app.services.actions import create_pending_action, resolve_pending_action


async def test_concurrent_leave_submissions_prevent_double_booking(
    seeded_test_db: None,
    test_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    clock = FrozenClock(datetime(2027, 3, 1, 2, 0, 0, tzinfo=UTC))

    async with test_session_factory() as session:
        e01 = (await session.execute(select(User).where(User.id == "E01"))).scalar_one()
        act1 = await create_pending_action(
            session,
            actor=e01,
            action_type="leave.submit",
            snapshot_json={"start_date": "2027-04-06", "end_date": "2027-04-08", "reason": "并发1"},
            clock=clock,
        )
        act2 = await create_pending_action(
            session,
            actor=e01,
            action_type="leave.submit",
            snapshot_json={"start_date": "2027-04-07", "end_date": "2027-04-09", "reason": "并发2"},
            clock=clock,
        )

    async def _run(action_id: str, key: str) -> str:
        try:
            await resolve_pending_action(
                test_session_factory,
                action_id=action_id,
                actor=e01,
                decision="confirm",
                idempotency_key=key,
                clock=clock,
            )
            return "ok"
        except HTTPException as exc:
            return f"err:{exc.status_code}"

    outcomes = await asyncio.gather(
        _run(act1.id, "conc-leave-1"),
        _run(act2.id, "conc-leave-2"),
    )
    assert sorted(outcomes) == ["err:409", "ok"]

    async with test_session_factory() as session:
        req_count = (await session.execute(select(func.count(Request.id)))).scalar_one()
        bal = (
            await session.execute(
                select(LeaveBalance).where(
                    LeaveBalance.employee_id == "E01",
                    LeaveBalance.year == 2027,
                )
            )
        ).scalar_one()
        assert req_count == 1
        assert bal.pending_days == 3


async def test_concurrent_meetings_opposite_participant_order_deadlock_free(
    seeded_test_db: None,
    test_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Two users concurrently booking the same slot with reversed participant lists."""
    clock = FrozenClock(datetime(2027, 3, 1, 2, 0, 0, tzinfo=UTC))
    start_iso = datetime(2027, 4, 12, 10, 0, tzinfo=BIZ_TZ).isoformat()
    end_iso = datetime(2027, 4, 12, 11, 0, tzinfo=BIZ_TZ).isoformat()

    async with test_session_factory() as session:
        e01 = (await session.execute(select(User).where(User.id == "E01"))).scalar_one()
        e02 = (await session.execute(select(User).where(User.id == "E02"))).scalar_one()
        act_e01 = await create_pending_action(
            session,
            actor=e01,
            action_type="meeting.create",
            snapshot_json={
                "title": "并发会议A",
                "start_at": start_iso,
                "end_at": end_iso,
                "participant_ids": ["E01", "E02"],
            },
            clock=clock,
        )
        act_e02 = await create_pending_action(
            session,
            actor=e02,
            action_type="meeting.create",
            snapshot_json={
                "title": "并发会议B",
                "start_at": start_iso,
                "end_at": end_iso,
                "participant_ids": ["E02", "E01"],
            },
            clock=clock,
        )

    async def _run(actor: User, action_id: str, key: str) -> str:
        try:
            await resolve_pending_action(
                test_session_factory,
                action_id=action_id,
                actor=actor,
                decision="confirm",
                idempotency_key=key,
                clock=clock,
            )
            return "ok"
        except HTTPException as exc:
            return f"err:{exc.status_code}"

    outcomes = await asyncio.gather(
        _run(e01, act_e01.id, "conc-mtg-1"),
        _run(e02, act_e02.id, "conc-mtg-2"),
    )
    assert sorted(outcomes) == ["err:409", "ok"]

    async with test_session_factory() as session:
        mtg_count = (await session.execute(select(func.count(Meeting.id)))).scalar_one()
        assert mtg_count == 1
