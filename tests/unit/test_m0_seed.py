from __future__ import annotations

from datetime import date

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.db.models import (
    CalendarLock,
    Department,
    LeaveBalance,
    PolicyClause,
    PolicyDocument,
    PolicyRule,
    User,
    WorkCalendar,
)
from backend.app.infrastructure.security import verify_password
from backend.scripts.seed_data import seed_database


async def test_seed_data_is_idempotent_and_complete(
    clean_test_db: None,
    test_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with test_session_factory() as session:
        first = await seed_database(session)
    async with test_session_factory() as session:
        second = await seed_database(session)

    assert first == second
    assert first.departments == 3
    assert first.users == 5
    assert first.calendar_locks == 5
    assert first.work_calendar_days == 365
    assert first.leave_balances == 5
    assert first.policy_documents == 3
    assert first.policy_clauses == 9
    assert first.policy_rules == 3

    async with test_session_factory() as session:
        assert (await session.execute(select(func.count(Department.id)))).scalar_one() == 3
        assert (await session.execute(select(func.count(User.id)))).scalar_one() == 5
        assert (await session.execute(select(func.count(CalendarLock.user_id)))).scalar_one() == 5
        assert (await session.execute(select(func.count(WorkCalendar.cal_date)))).scalar_one() == 365
        assert (await session.execute(select(func.count(LeaveBalance.id)))).scalar_one() == 5
        assert (await session.execute(select(func.count(PolicyDocument.id)))).scalar_one() == 3
        assert (await session.execute(select(func.count(PolicyClause.id)))).scalar_one() == 9
        assert (await session.execute(select(func.count(PolicyRule.id)))).scalar_one() == 3

        # Verify accounts, roles, and approval jurisdictions
        users = {u.id: u for u in (await session.execute(select(User))).scalars().all()}
        assert set(users.keys()) == {"E01", "E02", "M01", "M02", "H01"}
        assert users["E01"].role == "employee"
        assert users["E01"].manager_id == "M01"
        assert users["E02"].role == "employee"
        assert users["E02"].manager_id == "M02"
        assert users["M01"].role == "manager"
        assert users["M02"].role == "manager"
        assert users["H01"].role == "hr"
        assert verify_password("demo-password-E01", users["E01"].password_hash)

        depts = {d.id: d for d in (await session.execute(select(Department))).scalars().all()}
        assert depts["D_RD"].manager_id == "M01"
        assert depts["D_SALES"].manager_id == "M02"
        assert depts["D_HR"].manager_id == "H01"

        # Verify 2027 holiday and adjusted workday entries
        new_year = (
            await session.execute(
                select(WorkCalendar).where(WorkCalendar.cal_date == date(2027, 1, 1))
            )
        ).scalar_one()
        assert new_year.is_workday is False
        assert new_year.day_type == "holiday"

        adj = (
            await session.execute(
                select(WorkCalendar).where(WorkCalendar.cal_date == date(2027, 2, 14))
            )
        ).scalar_one()
        assert adj.is_workday is True
        assert adj.day_type == "adjusted_workday"
