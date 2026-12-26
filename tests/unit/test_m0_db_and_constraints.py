from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, OperationalError, StatementError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend.app.db.models import (
    LeaveBalance,
    Meeting,
    PendingAction,
    Request,
    Run,
    RunResume,
    Thread,
)


async def test_async_engine_isolation_and_utc_timezone(test_engine: AsyncEngine) -> None:
    async with test_engine.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT @@transaction_isolation, @@session.time_zone, DATABASE()")
            )
        ).one()
    assert row[0] == "READ-COMMITTED"
    assert row[1] == "+00:00"
    assert row[2].startswith("flowpilot_test")


async def test_utc_datetime_round_trip_and_naive_rejection(
    seeded_test_db: None,
    test_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    shanghai = timezone(timedelta(hours=8))
    start_biz = datetime(2027, 3, 10, 10, 0, 0, tzinfo=shanghai)
    end_biz = datetime(2027, 3, 10, 11, 30, 0, tzinfo=shanghai)
    now_utc = datetime(2027, 3, 1, 0, 0, 0, tzinfo=UTC)

    async with test_session_factory() as session:
        session.add(
            Meeting(
                id="MTG-UTC-1",
                title="时区测试会议",
                organizer_id="E01",
                start_at=start_biz,
                end_at=end_biz,
                status="scheduled",
                created_at=now_utc,
                updated_at=now_utc,
            )
        )
        await session.commit()

    async with test_session_factory() as session:
        raw = (
            await session.execute(
                text("SELECT DATE_FORMAT(start_at, '%Y-%m-%d %H:%i:%s') FROM meetings WHERE id = :id"),
                {"id": "MTG-UTC-1"},
            )
        ).scalar_one()
        assert raw == "2027-03-10 02:00:00"

        mtg = (await session.execute(select(Meeting).where(Meeting.id == "MTG-UTC-1"))).scalar_one()
        assert mtg.start_at.tzinfo == UTC
        assert mtg.start_at == datetime(2027, 3, 10, 2, 0, 0, tzinfo=UTC)

    # Naive datetime must be rejected
    async with test_session_factory() as session:
        session.add(
            Meeting(
                id="MTG-NAIVE",
                title="Naive",
                organizer_id="E01",
                start_at=datetime(2027, 3, 10, 10, 0, 0),
                end_at=datetime(2027, 3, 10, 11, 0, 0),
                status="scheduled",
                created_at=now_utc,
                updated_at=now_utc,
            )
        )
        with pytest.raises(StatementError, match="timezone-aware"):
            await session.commit()
        await session.rollback()


async def test_runs_active_slot_unique_constraint(
    seeded_test_db: None,
    test_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    now = datetime(2027, 3, 1, 1, 0, 0, tzinfo=UTC)

    async with test_session_factory() as session:
        session.add(Thread(id="THR-1", user_id="E01", title="Test", created_at=now, updated_at=now))
        await session.flush()
        session.add(
            Run(
                id="RUN-1",
                thread_id="THR-1",
                user_id="E01",
                route="leave",
                status="running",
                input_text="请两天年假",
                created_at=now,
                updated_at=now,
            )
        )
        await session.commit()

    # Second active run on same thread must fail uq_runs_thread_active_slot
    async with test_session_factory() as session:
        session.add(
            Run(
                id="RUN-2",
                thread_id="THR-1",
                user_id="E01",
                route="trip",
                status="waiting_interrupt",
                input_text="出差上海",
                created_at=now,
                updated_at=now,
            )
        )
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()

    # Transition RUN-1 to completed -> active_slot becomes NULL, allowing new runs
    async with test_session_factory() as session:
        run1 = (await session.execute(select(Run).where(Run.id == "RUN-1"))).scalar_one()
        assert run1.active_slot == 1
        run1.status = "completed"
        await session.commit()
        await session.refresh(run1)
        assert run1.active_slot is None

        # Multiple terminal runs + 1 new active run on same thread succeed
        session.add(
            Run(
                id="RUN-3",
                thread_id="THR-1",
                user_id="E01",
                route="lookup",
                status="failed",
                input_text="查制度",
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            Run(
                id="RUN-4",
                thread_id="THR-1",
                user_id="E01",
                route="meeting",
                status="queued",
                input_text="约会",
                created_at=now,
                updated_at=now,
            )
        )
        await session.commit()


async def test_check_and_unique_constraints(
    seeded_test_db: None,
    test_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    now = datetime(2027, 3, 1, 1, 0, 0, tzinfo=UTC)

    # 1. leave_balances CHECK: used_days + pending_days <= total_days
    async with test_session_factory() as session:
        bal = (
            await session.execute(
                select(LeaveBalance).where(
                    LeaveBalance.employee_id == "E01",
                    LeaveBalance.year == 2027,
                )
            )
        ).scalar_one()
        bal.used_days = 8
        bal.pending_days = 5  # 8 + 5 > 10
        with pytest.raises((IntegrityError, OperationalError), match="3819|Check constraint"):
            await session.commit()
        await session.rollback()

    # 2. requests CHECK: start_date <= end_date and budget_limit > 0
    async with test_session_factory() as session:
        session.add(
            Request(
                id="REQ-BAD-DATE",
                request_type="leave",
                employee_id="E01",
                department_id="D_RD",
                status="pending_manager",
                start_date=date(2027, 4, 10),
                end_date=date(2027, 4, 8),
                workdays=1,
                reason="倒置日期",
                created_at=now,
                updated_at=now,
            )
        )
        with pytest.raises((IntegrityError, OperationalError), match="3819|Check constraint"):
            await session.commit()
        await session.rollback()

    async with test_session_factory() as session:
        session.add(
            Request(
                id="REQ-BAD-BUDGET",
                request_type="trip",
                employee_id="E01",
                department_id="D_RD",
                status="pending_manager",
                start_date=date(2027, 4, 10),
                end_date=date(2027, 4, 12),
                workdays=2,
                reason="零预算",
                estimated_cost=Decimal("100.00"),
                budget_limit=Decimal("0.00"),
                created_at=now,
                updated_at=now,
            )
        )
        with pytest.raises((IntegrityError, OperationalError), match="3819|Check constraint"):
            await session.commit()
        await session.rollback()

    # 3. meetings CHECK: start_at < end_at
    async with test_session_factory() as session:
        session.add(
            Meeting(
                id="MTG-BAD-RANGE",
                title="反向时间",
                organizer_id="E01",
                start_at=now,
                end_at=now,
                status="scheduled",
                created_at=now,
                updated_at=now,
            )
        )
        with pytest.raises((IntegrityError, OperationalError), match="3819|Check constraint"):
            await session.commit()
        await session.rollback()

    # 4. run_resumes UNIQUE(run_id, interrupt_id)
    async with test_session_factory() as session:
        session.add(Thread(id="THR-R", user_id="E01", title="R", created_at=now, updated_at=now))
        await session.flush()
        session.add(
            Run(
                id="RUN-R",
                thread_id="THR-R",
                user_id="E01",
                status="waiting_interrupt",
                input_text="hi",
                created_at=now,
                updated_at=now,
            )
        )
        await session.commit()

        session.add(
            RunResume(
                run_id="RUN-R",
                interrupt_id="INT-1",
                user_id="E01",
                expected_revision=1,
                payload_json={"choice": "A"},
                created_at=now,
            )
        )
        await session.commit()

        session.add(
            RunResume(
                run_id="RUN-R",
                interrupt_id="INT-1",
                user_id="E01",
                expected_revision=1,
                payload_json={"choice": "B"},
                created_at=now,
            )
        )
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()

    # 5. pending_actions UNIQUE(actor_id, idempotency_key)
    async with test_session_factory() as session:
        expires = now + timedelta(minutes=10)
        session.add(
            PendingAction(
                id="ACT-1",
                actor_id="E01",
                action_type="leave.submit",
                snapshot_json={"days": 2},
                status="confirmed",
                idempotency_key="idem-key-1",
                expires_at=expires,
                created_at=now,
                updated_at=now,
            )
        )
        await session.commit()

        session.add(
            PendingAction(
                id="ACT-2",
                actor_id="E01",
                action_type="leave.submit",
                snapshot_json={"days": 2},
                status="confirmed",
                idempotency_key="idem-key-1",
                expires_at=expires,
                created_at=now,
                updated_at=now,
            )
        )
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()
