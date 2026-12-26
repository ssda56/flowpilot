"""Idempotent seed script for FlowPilot v3.1 M0 data.

Loads:
- Departments & approval jurisdictions (D_RD/M01, D_SALES/M02, D_HR/H01)
- Demo accounts (E01, E02, M01, M02, H01)
- Calendar locks for all users
- 2027 workday calendar (365 days)
- Initial 2027 annual leave balances
- Mock policy documents, policy clauses, and structured policy_rules

Usage:
    uv run python -m backend.scripts.seed_data
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.config import settings
from backend.app.db.engine import create_async_db_engine, create_session_factory
from backend.app.db.models import (
    CalendarLock,
    Department,
    HrScope,
    LeaveBalance,
    PolicyClause,
    PolicyDocument,
    PolicyRule,
    Role,
    User,
    UserRole,
    WorkCalendar,
)
from backend.app.infrastructure.clock import Clock, default_clock
from backend.app.infrastructure.security import hash_password

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES_DIR = REPO_ROOT / "fixtures"

# Deterministic salt per demo user so repeated seeding is strictly idempotent.
_DEMO_SALT_PREFIX = "flowpilot_m0_seed_"


@dataclass(frozen=True)
class SeedSummary:
    departments: int
    users: int
    calendar_locks: int
    work_calendar_days: int
    leave_balances: int
    policy_documents: int
    policy_clauses: int
    policy_rules: int


def _load_json(relative_path: str) -> dict[str, Any]:
    path = FIXTURES_DIR / relative_path
    return json.loads(path.read_text(encoding="utf-8"))


def _parse_date(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


def _deterministic_salt(user_id: str) -> str:
    import hashlib

    return hashlib.sha256(f"{_DEMO_SALT_PREFIX}{user_id}".encode()).hexdigest()[:32]


async def seed_database(
    session: AsyncSession,
    *,
    clock: Clock = default_clock,
    skip_calendar_if_populated: bool = False,
) -> SeedSummary:
    now: datetime = clock.now_utc()

    accounts_data = _load_json("accounts/seed_accounts.json")
    calendar_data = _load_json("calendars/work_calendar_2027.json")
    policies_data = _load_json("policies/seed_policies.json")

    # 0. Roles
    role_rows = accounts_data.get("roles", [])
    if role_rows:
        role_stmt = mysql_insert(Role).values(role_rows)
        role_stmt = role_stmt.on_duplicate_key_update(
            name=role_stmt.inserted.name,
            description=role_stmt.inserted.description,
        )
        await session.execute(role_stmt)

    # 1. Departments (insert without manager_id first to satisfy circular FK with users)
    dept_rows = [
        {
            "id": d["id"],
            "name": d["name"],
            "manager_id": None,
            "created_at": now,
        }
        for d in accounts_data["departments"]
    ]
    dept_stmt = mysql_insert(Department).values(dept_rows)
    dept_stmt = dept_stmt.on_duplicate_key_update(name=dept_stmt.inserted.name)
    await session.execute(dept_stmt)

    # 2. Users (managers/HR first so employee.manager_id FK is satisfied)
    users_ordered = sorted(
        accounts_data["users"],
        key=lambda u: 0 if u["manager_id"] is None else 1,
    )
    for u in users_ordered:
        pwd_hash = hash_password(u["password"], salt=_deterministic_salt(u["id"]))
        user_stmt = mysql_insert(User).values(
            id=u["id"],
            username=u["username"],
            display_name=u["display_name"],
            email=u["email"],
            password_hash=pwd_hash,
            role=u["role"],
            department_id=u["department_id"],
            manager_id=u["manager_id"],
            calendar_visibility=u.get("calendar_visibility", "busy_only"),
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        user_stmt = user_stmt.on_duplicate_key_update(
            display_name=user_stmt.inserted.display_name,
            email=user_stmt.inserted.email,
            role=user_stmt.inserted.role,
            department_id=user_stmt.inserted.department_id,
            manager_id=user_stmt.inserted.manager_id,
            calendar_visibility=user_stmt.inserted.calendar_visibility,
            is_active=user_stmt.inserted.is_active,
            updated_at=now,
        )
        await session.execute(user_stmt)

    # 2b. User roles & HR scopes
    user_role_rows = [
        {"user_id": u["id"], "role_code": role_code, "created_at": now}
        for u in accounts_data["users"]
        for role_code in u.get("roles", [u["role"]])
    ]
    if user_role_rows:
        ur_stmt = mysql_insert(UserRole).values(user_role_rows)
        ur_stmt = ur_stmt.on_duplicate_key_update(role_code=ur_stmt.inserted.role_code)
        await session.execute(ur_stmt)

    hr_scope_rows = [
        {"user_id": u["id"], "department_id": dept_id, "created_at": now}
        for u in accounts_data["users"]
        for dept_id in u.get("hr_scopes", [])
    ]
    if hr_scope_rows:
        hs_stmt = mysql_insert(HrScope).values(hr_scope_rows)
        hs_stmt = hs_stmt.on_duplicate_key_update(department_id=hs_stmt.inserted.department_id)
        await session.execute(hs_stmt)

    # 3. Bind department.manager_id approval jurisdictions now that users exist
    for d in accounts_data["departments"]:
        if d.get("manager_id"):
            upd = mysql_insert(Department).values(
                id=d["id"],
                name=d["name"],
                manager_id=d["manager_id"],
                created_at=now,
            )
            upd = upd.on_duplicate_key_update(manager_id=upd.inserted.manager_id)
            await session.execute(upd)

    # 4. Calendar locks for every user
    lock_rows = [
        {"user_id": u["id"], "version": 1, "updated_at": now}
        for u in accounts_data["users"]
    ]
    lock_stmt = mysql_insert(CalendarLock).values(lock_rows)
    lock_stmt = lock_stmt.on_duplicate_key_update(user_id=lock_stmt.inserted.user_id)
    await session.execute(lock_stmt)

    # 5. 2027 Work Calendar (chunked upsert to avoid large WAN packets)
    cal_year = int(calendar_data["year"])
    cal_rows = [
        {
            "cal_date": date.fromisoformat(d["cal_date"]),
            "is_workday": bool(d["is_workday"]),
            "day_type": d["day_type"],
            "holiday_name": d["holiday_name"],
        }
        for d in calendar_data["days"]
    ]
    if not skip_calendar_if_populated:
        chunk_size = 20
        for i in range(0, len(cal_rows), chunk_size):
            chunk = cal_rows[i : i + chunk_size]
            cal_stmt = mysql_insert(WorkCalendar).values(chunk)
            cal_stmt = cal_stmt.on_duplicate_key_update(
                is_workday=cal_stmt.inserted.is_workday,
                day_type=cal_stmt.inserted.day_type,
                holiday_name=cal_stmt.inserted.holiday_name,
            )
            await session.execute(cal_stmt)

    # 6. Initial 2027 Leave Balances (do not clobber used_days/pending_days on re-seed)
    balance_rows = [
        {
            "employee_id": u["id"],
            "year": cal_year,
            "total_days": int(u["annual_leave_2027"]),
            "used_days": 0,
            "pending_days": 0,
            "version": 1,
            "updated_at": now,
        }
        for u in accounts_data["users"]
    ]
    bal_stmt = mysql_insert(LeaveBalance).values(balance_rows)
    bal_stmt = bal_stmt.on_duplicate_key_update(total_days=bal_stmt.inserted.total_days)
    await session.execute(bal_stmt)

    # 7. Policy Documents & Clauses
    clause_count = 0
    for doc in policies_data["documents"]:
        doc_stmt = mysql_insert(PolicyDocument).values(
            id=doc["id"],
            code=doc["code"],
            title=doc["title"],
            category=doc["category"],
            version=doc["version"],
            effective_from=date.fromisoformat(doc["effective_from"]),
            effective_to=_parse_date(doc.get("effective_to")),
            visibility=doc["visibility"],
            is_active=bool(doc["is_active"]),
            created_at=now,
        )
        doc_stmt = doc_stmt.on_duplicate_key_update(
            title=doc_stmt.inserted.title,
            category=doc_stmt.inserted.category,
            version=doc_stmt.inserted.version,
            effective_from=doc_stmt.inserted.effective_from,
            effective_to=doc_stmt.inserted.effective_to,
            visibility=doc_stmt.inserted.visibility,
            is_active=doc_stmt.inserted.is_active,
        )
        await session.execute(doc_stmt)

        clause_rows = [
            {
                "id": cl["id"],
                "document_id": doc["id"],
                "clause_no": cl["clause_no"],
                "heading": cl["heading"],
                "content": cl["content"],
                "visibility": cl["visibility"],
                "effective_from": date.fromisoformat(cl["effective_from"]),
                "effective_to": _parse_date(cl.get("effective_to")),
                "is_active": bool(cl["is_active"]),
                "created_at": now,
            }
            for cl in doc["clauses"]
        ]
        clause_count += len(clause_rows)
        for row in clause_rows:
            cl_stmt = mysql_insert(PolicyClause).values(row)
            cl_stmt = cl_stmt.on_duplicate_key_update(
                heading=cl_stmt.inserted.heading,
                content=cl_stmt.inserted.content,
                visibility=cl_stmt.inserted.visibility,
                effective_from=cl_stmt.inserted.effective_from,
                effective_to=cl_stmt.inserted.effective_to,
                is_active=cl_stmt.inserted.is_active,
            )
            await session.execute(cl_stmt)

    # 8. Policy Rules
    rule_rows = [
        {
            "id": r["id"],
            "rule_key": r["rule_key"],
            "category": r["category"],
            "document_id": r.get("document_id"),
            "rule_value_json": r["rule_value_json"],
            "effective_from": date.fromisoformat(r["effective_from"]),
            "effective_to": _parse_date(r.get("effective_to")),
            "version": int(r["version"]),
            "is_active": bool(r["is_active"]),
            "updated_at": now,
        }
        for r in policies_data["rules"]
    ]
    for row in rule_rows:
        rule_stmt = mysql_insert(PolicyRule).values(row)
        rule_stmt = rule_stmt.on_duplicate_key_update(
            category=rule_stmt.inserted.category,
            document_id=rule_stmt.inserted.document_id,
            rule_value_json=rule_stmt.inserted.rule_value_json,
            effective_from=rule_stmt.inserted.effective_from,
            effective_to=rule_stmt.inserted.effective_to,
            version=rule_stmt.inserted.version,
            is_active=rule_stmt.inserted.is_active,
            updated_at=now,
        )
        await session.execute(rule_stmt)

    await session.commit()

    return SeedSummary(
        departments=len(dept_rows),
        users=len(users_ordered),
        calendar_locks=len(lock_rows),
        work_calendar_days=len(cal_rows),
        leave_balances=len(balance_rows),
        policy_documents=len(policies_data["documents"]),
        policy_clauses=clause_count,
        policy_rules=len(rule_rows),
    )


async def _main() -> None:
    engine = create_async_db_engine(settings.mysql_url)
    session_factory = create_session_factory(engine)
    try:
        async with session_factory() as session:
            summary = await seed_database(session)
        print(f"Seed complete: {summary}")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(_main())
