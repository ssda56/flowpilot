from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.db.models import (
    AuditLog,
    CalendarLock,
    LeaveBalance,
    PolicyRule,
    Request,
    RequestApproval,
    User,
    WorkCalendar,
)
from backend.app.domain.calculations import CalendarDataMissingError, count_workdays
from backend.app.infrastructure.clock import Clock, default_clock
from backend.app.services.rbac import (
    get_hr_scope_department_ids,
    get_managed_department_ids,
    get_user_roles,
    resolve_l1_manager,
    resolve_l2_hr,
)

# §2.7 strict priority order (index 0 = highest priority)
BLOCKED_REASON_PRIORITY: tuple[str, ...] = (
    "calendar_data_missing",
    "policy_rule_missing",
    "balance_record_missing",
    "approver_missing",
    "approver_inactive",
    "approver_self_conflict",
)
_PRIORITY_RANK: dict[str, int] = {
    reason: idx for idx, reason in enumerate(BLOCKED_REASON_PRIORITY)
}


def pick_highest_priority_block(
    candidates: Sequence[tuple[str, str]],
) -> tuple[str, str] | None:
    if not candidates:
        return None
    return min(candidates, key=lambda item: _PRIORITY_RANK.get(item[0], 999))


def mark_request_blocked(
    req: Request,
    reason: str,
    detail: str,
    now: datetime,
) -> None:
    req.processing_status = "blocked"
    req.blocked_reason = reason
    req.blocked_at = now
    req.blocked_detail = detail
    req.updated_at = now


def clear_request_blocked(req: Request, now: datetime) -> None:
    req.processing_status = "normal"
    req.blocked_reason = None
    req.blocked_at = None
    req.blocked_detail = None
    req.updated_at = now


async def load_calendar_map(
    session: AsyncSession,
    start_date: date,
    end_date: date,
) -> dict[date, bool]:
    stmt = select(WorkCalendar).where(
        WorkCalendar.cal_date >= start_date,
        WorkCalendar.cal_date <= end_date,
    )
    rows = (await session.execute(stmt)).scalars().all()
    return {row.cal_date: row.is_workday for row in rows}


async def load_active_policy_rule(
    session: AsyncSession,
    category: str,
    ref_date: date,
) -> PolicyRule | None:
    stmt = (
        select(PolicyRule)
        .where(
            PolicyRule.category == category,
            PolicyRule.is_active.is_(True),
            PolicyRule.effective_from <= ref_date,
        )
        .order_by(PolicyRule.version.desc())
    )
    rules = (await session.execute(stmt)).scalars().all()
    for rule in rules:
        if rule.effective_to is None or rule.effective_to >= ref_date:
            return rule
    return None


async def evaluate_request_blocking(
    session: AsyncSession,
    *,
    request_type: str,
    status_stage: str,
    employee: User,
    start_date: date,
    end_date: date,
    calendar_map: Mapping[date, bool],
    active_rule: PolicyRule | None,
    balance: LeaveBalance | None,
) -> tuple[str | None, str | None, User | None]:
    """Evaluate all 6 §2.7 blocking reasons and return (reason, detail, resolved_approver)."""
    blocks: list[tuple[str, str]] = []

    # 1. calendar_data_missing
    try:
        count_workdays(start_date, end_date, calendar_map)
    except CalendarDataMissingError as exc:
        blocks.append(("calendar_data_missing", str(exc)))

    # 2. policy_rule_missing
    if active_rule is None:
        blocks.append(("policy_rule_missing", f"缺少生效中的 {request_type} 规则配置"))

    # 3. balance_record_missing (leave only)
    if request_type == "leave" and balance is None:
        blocks.append(
            (
                "balance_record_missing",
                f"员工 {employee.id} 缺少 {start_date.year} 年度年假余额记录",
            )
        )

    # 4-6. approver_missing / approver_inactive / approver_self_conflict
    resolved_approver: User | None = None
    if status_stage == "pending_manager":
        approver, reason, detail = await resolve_l1_manager(session, employee)
        resolved_approver = approver
        if reason and detail:
            blocks.append((reason, detail))
    elif status_stage == "pending_hr":
        approver, reason, detail = await resolve_l2_hr(session, employee)
        resolved_approver = approver
        if reason and detail:
            blocks.append((reason, detail))

    chosen = pick_highest_priority_block(blocks)
    if chosen is not None:
        return chosen[0], chosen[1], resolved_approver
    return None, None, resolved_approver


async def _assert_maintenance_permission(
    session: AsyncSession,
    actor: User,
    req: Request,
) -> None:
    roles = await get_user_roles(session, actor)
    if "admin" in roles:
        return
    if "hr" in roles:
        hr_depts = set(await get_hr_scope_department_ids(session, actor.id))
        if req.department_id in hr_depts:
            return
    if "manager" in roles:
        managed = set(await get_managed_department_ids(session, actor.id))
        if req.department_id in managed:
            return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Insufficient permissions to maintain blocked request",
    )


async def recover_blocked_request(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    request_id: str,
    actor: User,
    clock: Clock = default_clock,
) -> dict[str, Any]:
    """Re-evaluate a blocked request; restore normal processing if all blockers are resolved."""
    now = clock.now_utc()
    async with session_factory() as session, session.begin():
        req_peek = (
            await session.execute(select(Request).where(Request.id == request_id))
        ).scalar_one_or_none()
        if req_peek is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Request not found")

        await _assert_maintenance_permission(session, actor, req_peek)

        # Strict lock order: calendar_locks -> leave_balances -> requests
        await session.execute(
            select(CalendarLock)
            .where(CalendarLock.user_id == req_peek.employee_id)
            .with_for_update()
        )
        balance: LeaveBalance | None = None
        if req_peek.request_type == "leave":
            balance = (
                await session.execute(
                    select(LeaveBalance)
                    .where(
                        LeaveBalance.employee_id == req_peek.employee_id,
                        LeaveBalance.year == req_peek.start_date.year,
                    )
                    .with_for_update()
                )
            ).scalar_one_or_none()

        req = (
            await session.execute(select(Request).where(Request.id == request_id).with_for_update())
        ).scalar_one()

        if req.processing_status != "blocked":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Request is not blocked (current: {req.processing_status})",
            )

        employee = (
            await session.execute(select(User).where(User.id == req.employee_id))
        ).scalar_one()
        calendar_map = await load_calendar_map(session, req.start_date, req.end_date)
        active_rule = await load_active_policy_rule(session, req.request_type, req.start_date)

        reason, detail, approver = await evaluate_request_blocking(
            session,
            request_type=req.request_type,
            status_stage=req.status,
            employee=employee,
            start_date=req.start_date,
            end_date=req.end_date,
            calendar_map=calendar_map,
            active_rule=active_rule,
            balance=balance,
        )

        if reason is not None:
            mark_request_blocked(req, reason, detail or reason, now)
            req.version += 1
            session.add(
                AuditLog(
                    actor_id=actor.id,
                    action="request.recover_still_blocked",
                    resource_type="request",
                    resource_id=req.id,
                    detail_json={"blocked_reason": reason, "blocked_detail": detail},
                    created_at=now,
                )
            )
            return {
                "request_id": req.id,
                "recovered": False,
                "processing_status": req.processing_status,
                "blocked_reason": req.blocked_reason,
                "blocked_detail": req.blocked_detail,
            }

        # Repair pending approval step approver if resolved
        step_order = 1 if req.status == "pending_manager" else 2
        if approver is not None and req.status in ("pending_manager", "pending_hr"):
            step = (
                await session.execute(
                    select(RequestApproval).where(
                        RequestApproval.request_id == req.id,
                        RequestApproval.step_order == step_order,
                    )
                )
            ).scalar_one_or_none()
            if step is not None:
                step.approver_id = approver.id
            else:
                session.add(
                    RequestApproval(
                        request_id=req.id,
                        step_order=step_order,
                        approver_role="manager" if step_order == 1 else "hr",
                        approver_id=approver.id,
                        decision="pending",
                        created_at=now,
                    )
                )

        clear_request_blocked(req, now)
        req.version += 1
        session.add(
            AuditLog(
                actor_id=actor.id,
                action="request.recovered",
                resource_type="request",
                resource_id=req.id,
                detail_json={"status": req.status, "approver_id": approver.id if approver else None},
                created_at=now,
            )
        )
        return {
            "request_id": req.id,
            "recovered": True,
            "processing_status": req.processing_status,
            "status": req.status,
            "approver_id": approver.id if approver else None,
        }


async def terminate_blocked_request(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    request_id: str,
    actor: User,
    reason_note: str = "maintenance_termination",
    clock: Clock = default_clock,
) -> dict[str, Any]:
    """Terminate a blocked request and release any reserved leave pending_days."""
    now = clock.now_utc()
    async with session_factory() as session, session.begin():
        req_peek = (
            await session.execute(select(Request).where(Request.id == request_id))
        ).scalar_one_or_none()
        if req_peek is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Request not found")

        await _assert_maintenance_permission(session, actor, req_peek)

        # Strict lock order: calendar_locks -> leave_balances -> requests
        await session.execute(
            select(CalendarLock)
            .where(CalendarLock.user_id == req_peek.employee_id)
            .with_for_update()
        )
        balance: LeaveBalance | None = None
        if req_peek.request_type == "leave":
            balance = (
                await session.execute(
                    select(LeaveBalance)
                    .where(
                        LeaveBalance.employee_id == req_peek.employee_id,
                        LeaveBalance.year == req_peek.start_date.year,
                    )
                    .with_for_update()
                )
            ).scalar_one_or_none()

        req = (
            await session.execute(select(Request).where(Request.id == request_id).with_for_update())
        ).scalar_one()

        if req.processing_status != "blocked":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Only blocked requests can be terminated (current: {req.processing_status})",
            )

        released_days = 0
        if (
            req.request_type == "leave"
            and req.status in ("pending_manager", "pending_hr")
            and balance is not None
            and req.workdays > 0
        ):
            released_days = min(balance.pending_days, req.workdays)
            balance.pending_days -= released_days
            balance.version += 1
            balance.updated_at = now

        req.processing_status = "terminated"
        req.status = "cancelled"
        req.version += 1
        req.updated_at = now

        session.add(
            AuditLog(
                actor_id=actor.id,
                action="request.terminated",
                resource_type="request",
                resource_id=req.id,
                detail_json={
                    "reason_note": reason_note,
                    "previous_blocked_reason": req.blocked_reason,
                    "released_pending_days": released_days,
                },
                created_at=now,
            )
        )

        return {
            "request_id": req.id,
            "processing_status": req.processing_status,
            "status": req.status,
            "released_pending_days": released_days,
        }
