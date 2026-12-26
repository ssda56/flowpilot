from __future__ import annotations

import hashlib
import json
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from backend.app.db.models import (
    AuditLog,
    CalendarLock,
    LeaveBalance,
    Meeting,
    MeetingParticipant,
    PendingAction,
    Request,
    RequestApproval,
    RescheduleRequest,
    User,
)
from backend.app.domain.calculations import (
    CalendarDataMissingError,
    CostItem,
    DomainValidationError,
    count_workdays,
    sum_costs,
    to_money,
)
from backend.app.domain.conflicts import (
    ConflictReport,
    ConflictService,
    ExistingMeetingSpan,
    ExistingRequestSpan,
)
from backend.app.infrastructure.clock import BIZ_TZ, Clock, default_clock
from backend.app.services.blocking import (
    evaluate_request_blocking,
    load_active_policy_rule,
    load_calendar_map,
    mark_request_blocked,
)
from backend.app.services.rbac import (
    is_hr_for_department,
    is_manager_of_employee,
    resolve_l2_hr,
)

ACTION_TTL_MINUTES = 10
MAX_DEADLOCK_RETRIES = 1
MYSQL_DEADLOCK_ERRNO = 1213

ALLOWED_ACTION_TYPES: frozenset[str] = frozenset(
    {
        "leave.submit",
        "trip.submit",
        "request.withdraw",
        "approval.approve",
        "approval.reject",
        "meeting.create",
        "meeting.move",
        "meeting.cancel",
        "reschedule.request",
        "reschedule.accept",
        "reschedule.reject",
    }
)


def compute_payload_hash(action_type: str, snapshot_json: dict[str, Any]) -> str:
    canonical = json.dumps(
        {"action_type": action_type, "snapshot": snapshot_json},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _is_deadlock(exc: DBAPIError) -> bool:
    orig = getattr(exc, "orig", None)
    if orig is None:
        return False
    args = getattr(orig, "args", ())
    return bool(args and args[0] == MYSQL_DEADLOCK_ERRNO)


def _parse_iso_dt(value: str, *, field: str) -> datetime:
    try:
        dt = datetime.fromisoformat(value)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid ISO datetime for {field}: {value!r}",
        ) from exc
    if dt.tzinfo is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"{field} must include timezone offset",
        )
    return dt


def _parse_iso_date(value: str, *, field: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid ISO date for {field}: {value!r}",
        ) from exc


async def create_pending_action(
    session: AsyncSession,
    *,
    actor: User,
    action_type: str,
    snapshot_json: dict[str, Any],
    target_type: str | None = None,
    target_id: str | None = None,
    expected_version: int | None = None,
    policy_version: str | None = None,
    run_id: str | None = None,
    clock: Clock = default_clock,
) -> PendingAction:
    if action_type not in ALLOWED_ACTION_TYPES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Unsupported action_type: {action_type!r}",
        )

    now = clock.now_utc()
    action = PendingAction(
        id=f"ACT-{uuid.uuid4().hex[:16].upper()}",
        run_id=run_id,
        actor_id=actor.id,
        action_type=action_type,
        target_type=target_type,
        target_id=target_id,
        expected_version=expected_version,
        policy_version=policy_version,
        snapshot_json=snapshot_json,
        payload_hash=compute_payload_hash(action_type, snapshot_json),
        status="pending",
        idempotency_key=None,
        result_json=None,
        expires_at=now + timedelta(minutes=ACTION_TTL_MINUTES),
        resolved_at=None,
        created_at=now,
        updated_at=now,
    )
    session.add(action)
    await session.commit()
    await session.refresh(action)
    return action


# ---------------------------------------------------------------------------
# Strict lock-order helpers:
#   1. pending_actions
#   2. calendar_locks (user_id ASC)
#   3. leave_balances (employee_id, year)
#   4. requests (id ASC)
#   5. meetings (id ASC)
#   6. reschedule_requests (id ASC)
# ---------------------------------------------------------------------------


async def _lock_calendar_users(session: AsyncSession, user_ids: set[str]) -> None:
    if not user_ids:
        return
    ordered = sorted(user_ids)
    await session.execute(
        select(CalendarLock)
        .where(CalendarLock.user_id.in_(ordered))
        .order_by(CalendarLock.user_id.asc())
        .with_for_update()
    )


async def _lock_leave_balance(
    session: AsyncSession,
    employee_id: str,
    year: int,
) -> LeaveBalance | None:
    return (
        await session.execute(
            select(LeaveBalance)
            .where(LeaveBalance.employee_id == employee_id, LeaveBalance.year == year)
            .with_for_update()
        )
    ).scalar_one_or_none()


async def _load_existing_requests_for_users(
    session: AsyncSession,
    user_ids: set[str],
    *,
    for_update: bool = False,
) -> list[ExistingRequestSpan]:
    stmt = (
        select(Request)
        .where(
            Request.employee_id.in_(sorted(user_ids)),
            Request.status.in_(("pending_manager", "pending_hr", "approved")),
        )
        .order_by(Request.id.asc())
    )
    if for_update:
        stmt = stmt.with_for_update()
    rows = (await session.execute(stmt)).scalars().all()
    return [
        ExistingRequestSpan(
            id=r.id,
            request_type=r.request_type,  # type: ignore[arg-type]
            status=r.status,
            start_date=r.start_date,
            end_date=r.end_date,
            employee_id=r.employee_id,
        )
        for r in rows
    ]


async def _load_existing_meetings_for_users(
    session: AsyncSession,
    user_ids: set[str],
    *,
    for_update: bool = False,
) -> list[ExistingMeetingSpan]:
    mtg_ids = list(
        (
            await session.execute(
                select(MeetingParticipant.meeting_id)
                .where(MeetingParticipant.user_id.in_(sorted(user_ids)))
                .distinct()
            )
        )
        .scalars()
        .all()
    )
    if not mtg_ids:
        return []
    stmt = (
        select(Meeting)
        .where(Meeting.id.in_(sorted(mtg_ids)), Meeting.status == "scheduled")
        .order_by(Meeting.id.asc())
    )
    if for_update:
        stmt = stmt.with_for_update()
    meetings = (await session.execute(stmt)).scalars().all()
    if not meetings:
        return []
    active_ids = [m.id for m in meetings]
    parts = (
        await session.execute(
            select(MeetingParticipant).where(MeetingParticipant.meeting_id.in_(active_ids))
        )
    ).scalars().all()
    by_mtg: dict[str, list[str]] = {}
    for p in parts:
        by_mtg.setdefault(p.meeting_id, []).append(p.user_id)
    return [
        ExistingMeetingSpan(
            id=m.id,
            title=m.title,
            start_at=m.start_at,
            end_at=m.end_at,
            participant_ids=tuple(sorted(by_mtg.get(m.id, []))),
        )
        for m in meetings
    ]


def _raise_if_blocked_conflict(report: ConflictReport) -> None:
    if report.is_blocked:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "error": "conflict_blocked",
                "conflicts": report.to_dict(),
            },
        )


async def _execute_leave_submit(
    session: AsyncSession,
    action: PendingAction,
    actor: User,
    now: datetime,
) -> dict[str, Any]:
    snap = action.snapshot_json
    start_date = _parse_iso_date(str(snap["start_date"]), field="start_date")
    end_date = _parse_iso_date(str(snap["end_date"]), field="end_date")
    reason = str(snap.get("reason", "")).strip() or "年假申请"

    # Lock order: 2. calendar_locks -> 3. leave_balances -> 4. requests -> 5. meetings
    await _lock_calendar_users(session, {actor.id})
    balance = await _lock_leave_balance(session, actor.id, start_date.year)
    existing_reqs = await _load_existing_requests_for_users(session, {actor.id}, for_update=True)
    existing_mtgs = await _load_existing_meetings_for_users(session, {actor.id}, for_update=True)

    calendar_map = await load_calendar_map(session, start_date, end_date)
    active_rule = await load_active_policy_rule(session, "leave", start_date)

    workdays = 0
    calendar_missing = False
    try:
        wd_res = count_workdays(start_date, end_date, calendar_map)
        workdays = wd_res.workdays
    except CalendarDataMissingError:
        calendar_missing = True
    except DomainValidationError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    rule_vals = active_rule.rule_value_json if active_rule else {}
    max_warn = int(rule_vals.get("max_consecutive_workdays_warn", 5))
    remaining = (
        balance.total_days - balance.used_days - balance.pending_days
        if balance is not None
        else None
    )

    # Check §2.7 blocking before conflict balance check if calendar/rule/balance/approver is missing
    blocked_reason, blocked_detail, l1_approver = await evaluate_request_blocking(
        session,
        request_type="leave",
        status_stage="pending_manager",
        employee=actor,
        start_date=start_date,
        end_date=end_date,
        calendar_map=calendar_map,
        active_rule=active_rule,
        balance=balance,
    )

    if not calendar_missing:
        report = ConflictService.evaluate_leave(
            start_date=start_date,
            end_date=end_date,
            workdays=workdays,
            remaining_days=remaining,
            existing_requests=existing_reqs,
            existing_meetings=existing_mtgs,
            max_consecutive_workdays_warn=max_warn,
        )
        _raise_if_blocked_conflict(report)
    else:
        report = ConflictReport(decision="ALLOW", items=())

    req_id = f"REQ-{uuid.uuid4().hex[:12].upper()}"
    req = Request(
        id=req_id,
        request_type="leave",
        employee_id=actor.id,
        department_id=actor.department_id,
        status="pending_manager",
        processing_status="normal",
        start_date=start_date,
        end_date=end_date,
        workdays=workdays,
        reason=reason,
        estimated_cost=Decimal("0.00"),
        payload_json=snap,
        policy_version=str(active_rule.version) if active_rule else action.policy_version,
        version=1,
        created_at=now,
        updated_at=now,
    )
    if blocked_reason is not None:
        mark_request_blocked(req, blocked_reason, blocked_detail or blocked_reason, now)
    session.add(req)
    await session.flush()

    if balance is not None and workdays > 0:
        balance.pending_days += workdays
        balance.version += 1
        balance.updated_at = now

    if l1_approver is not None:
        session.add(
            RequestApproval(
                request_id=req.id,
                step_order=1,
                approver_role="manager",
                approver_id=l1_approver.id,
                decision="pending",
                created_at=now,
            )
        )
    l2_hr, _, _ = await resolve_l2_hr(session, actor)
    if l2_hr is not None:
        session.add(
            RequestApproval(
                request_id=req.id,
                step_order=2,
                approver_role="hr",
                approver_id=l2_hr.id,
                decision="pending",
                created_at=now,
            )
        )

    session.add(
        AuditLog(
            actor_id=actor.id,
            action="leave.submit",
            resource_type="request",
            resource_id=req.id,
            detail_json={
                "workdays": workdays,
                "processing_status": req.processing_status,
                "blocked_reason": req.blocked_reason,
            },
            created_at=now,
        )
    )
    return {
        "action_type": action.action_type,
        "request_id": req.id,
        "status": req.status,
        "processing_status": req.processing_status,
        "blocked_reason": req.blocked_reason,
        "workdays": workdays,
        "conflicts": report.to_dict(),
    }


async def _execute_trip_submit(
    session: AsyncSession,
    action: PendingAction,
    actor: User,
    now: datetime,
) -> dict[str, Any]:
    snap = action.snapshot_json
    start_date = _parse_iso_date(str(snap["start_date"]), field="start_date")
    end_date = _parse_iso_date(str(snap["end_date"]), field="end_date")
    reason = str(snap.get("reason", "")).strip() or "公务差旅"
    departure_city = str(snap.get("departure_city", "")).strip() or None
    destination_city = str(snap.get("destination_city", "")).strip() or None

    arrival_at = (
        _parse_iso_dt(str(snap["transport_arrival_at"]), field="transport_arrival_at")
        if snap.get("transport_arrival_at")
        else None
    )
    return_at = (
        _parse_iso_dt(str(snap["transport_return_at"]), field="transport_return_at")
        if snap.get("transport_return_at")
        else None
    )
    dest_mtg_at = (
        _parse_iso_dt(
            str(snap["destination_meeting_start_at"]),
            field="destination_meeting_start_at",
        )
        if snap.get("destination_meeting_start_at")
        else None
    )
    commute_minutes = int(snap.get("commute_minutes", 0))

    # Lock order: 2. calendar_locks -> 4. requests -> 5. meetings
    await _lock_calendar_users(session, {actor.id})
    existing_reqs = await _load_existing_requests_for_users(session, {actor.id}, for_update=True)
    existing_mtgs = await _load_existing_meetings_for_users(session, {actor.id}, for_update=True)

    calendar_map = await load_calendar_map(session, start_date, end_date)
    active_rule = await load_active_policy_rule(session, "trip", start_date)
    rule_vals = active_rule.rule_value_json if active_rule else {}

    trip_days = (end_date - start_date).days + 1
    hotel_nights = int(snap.get("hotel_nights", max(0, trip_days - 1)))
    hotel_unit_price = to_money(snap.get("hotel_unit_price", "0.00"), field="hotel_unit_price")
    daily_allowance = to_money(
        snap.get("daily_allowance", rule_vals.get("daily_allowance", "180.00")),
        field="daily_allowance",
    )
    raw_items = snap.get("cost_items", [])
    cost_items = [
        CostItem(name=str(i.get("name", "item")), amount=i["amount"]) for i in raw_items
    ]
    budget_limit = (
        to_money(snap["budget_limit"], field="budget_limit")
        if snap.get("budget_limit") is not None
        else None
    )
    try:
        cost_summary = sum_costs(
            cost_items,
            hotel_nights=hotel_nights,
            hotel_unit_price=hotel_unit_price,
            daily_allowance=daily_allowance,
            trip_days=trip_days,
            budget_limit=budget_limit,
        )
    except DomainValidationError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    hard_cap = Decimal(str(rule_vals.get("hard_budget_cap", "5000.00")))
    tier1 = set(rule_vals.get("tier1_cities", ["北京", "上海", "广州", "深圳"]))
    hotel_cap = Decimal(
        str(
            rule_vals.get("hotel_cap_tier1", "600.00")
            if destination_city in tier1
            else rule_vals.get("hotel_cap_other", "450.00")
        )
    )
    buffer_minutes = int(rule_vals.get("arrival_buffer_minutes", 30))

    report = ConflictService.evaluate_trip(
        start_date=start_date,
        end_date=end_date,
        estimated_cost=cost_summary.grand_total,
        hard_budget_cap=hard_cap,
        budget_limit=budget_limit,
        hotel_unit_price=hotel_unit_price if hotel_nights > 0 else None,
        hotel_cap=hotel_cap if hotel_nights > 0 else None,
        existing_requests=existing_reqs,
        existing_meetings=existing_mtgs,
        transport_arrival_at=arrival_at,
        transport_return_at=return_at,
        destination_meeting_start_at=dest_mtg_at,
        commute_minutes=commute_minutes,
        arrival_buffer_minutes=buffer_minutes,
    )
    _raise_if_blocked_conflict(report)

    blocked_reason, blocked_detail, l1_approver = await evaluate_request_blocking(
        session,
        request_type="trip",
        status_stage="pending_manager",
        employee=actor,
        start_date=start_date,
        end_date=end_date,
        calendar_map=calendar_map,
        active_rule=active_rule,
        balance=None,
    )

    workdays = 0
    try:
        workdays = count_workdays(start_date, end_date, calendar_map).workdays
    except DomainValidationError:
        workdays = 0

    req_id = f"REQ-{uuid.uuid4().hex[:12].upper()}"
    req = Request(
        id=req_id,
        request_type="trip",
        employee_id=actor.id,
        department_id=actor.department_id,
        status="pending_manager",
        processing_status="normal",
        start_date=start_date,
        end_date=end_date,
        workdays=workdays,
        reason=reason,
        departure_city=departure_city,
        destination_city=destination_city,
        transport_arrival_at=arrival_at,
        transport_return_at=return_at,
        estimated_cost=cost_summary.grand_total,
        budget_limit=budget_limit,
        payload_json=snap,
        policy_version=str(active_rule.version) if active_rule else action.policy_version,
        version=1,
        created_at=now,
        updated_at=now,
    )
    if blocked_reason is not None:
        mark_request_blocked(req, blocked_reason, blocked_detail or blocked_reason, now)
    session.add(req)
    await session.flush()

    if l1_approver is not None:
        session.add(
            RequestApproval(
                request_id=req.id,
                step_order=1,
                approver_role="manager",
                approver_id=l1_approver.id,
                decision="pending",
                created_at=now,
            )
        )

    session.add(
        AuditLog(
            actor_id=actor.id,
            action="trip.submit",
            resource_type="request",
            resource_id=req.id,
            detail_json={
                "estimated_cost": str(cost_summary.grand_total),
                "processing_status": req.processing_status,
                "blocked_reason": req.blocked_reason,
            },
            created_at=now,
        )
    )
    return {
        "action_type": action.action_type,
        "request_id": req.id,
        "status": req.status,
        "processing_status": req.processing_status,
        "blocked_reason": req.blocked_reason,
        "estimated_cost": str(cost_summary.grand_total),
        "conflicts": report.to_dict(),
    }


async def _execute_request_withdraw(
    session: AsyncSession,
    action: PendingAction,
    actor: User,
    now: datetime,
) -> dict[str, Any]:
    request_id = str(action.target_id or action.snapshot_json.get("request_id", ""))
    req_peek = (
        await session.execute(select(Request).where(Request.id == request_id))
    ).scalar_one_or_none()
    if req_peek is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Request not found")
    if req_peek.employee_id != actor.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the requester can withdraw this request",
        )

    # Lock order: 2. calendar_locks -> 3. leave_balances -> 4. requests
    await _lock_calendar_users(session, {req_peek.employee_id})
    balance = (
        await _lock_leave_balance(session, req_peek.employee_id, req_peek.start_date.year)
        if req_peek.request_type == "leave"
        else None
    )
    req = (
        await session.execute(select(Request).where(Request.id == request_id).with_for_update())
    ).scalar_one()

    if action.expected_version is not None and req.version != action.expected_version:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Request version mismatch")
    if req.status not in ("pending_manager", "pending_hr"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot withdraw request in status {req.status}",
        )

    if req.request_type == "leave" and balance is not None and req.workdays > 0:
        release = min(balance.pending_days, req.workdays)
        balance.pending_days -= release
        balance.version += 1
        balance.updated_at = now

    req.status = "withdrawn"
    req.processing_status = "normal"
    req.blocked_reason = None
    req.blocked_at = None
    req.version += 1
    req.updated_at = now

    session.add(
        AuditLog(
            actor_id=actor.id,
            action="request.withdraw",
            resource_type="request",
            resource_id=req.id,
            detail_json={"status": req.status},
            created_at=now,
        )
    )
    return {"action_type": action.action_type, "request_id": req.id, "status": req.status}


async def _execute_approval_decision(
    session: AsyncSession,
    action: PendingAction,
    actor: User,
    now: datetime,
    *,
    approve: bool,
) -> dict[str, Any]:
    request_id = str(action.target_id or action.snapshot_json.get("request_id", ""))
    comment = str(action.snapshot_json.get("comment", "")).strip() or None

    req_peek = (
        await session.execute(select(Request).where(Request.id == request_id))
    ).scalar_one_or_none()
    if req_peek is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Request not found")

    # Lock order: 2. calendar_locks -> 3. leave_balances -> 4. requests
    await _lock_calendar_users(session, {req_peek.employee_id})
    balance = (
        await _lock_leave_balance(session, req_peek.employee_id, req_peek.start_date.year)
        if req_peek.request_type == "leave"
        else None
    )
    req = (
        await session.execute(select(Request).where(Request.id == request_id).with_for_update())
    ).scalar_one()

    if action.expected_version is not None and req.version != action.expected_version:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Request version mismatch")
    if req.processing_status == "blocked":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Request is blocked ({req.blocked_reason}) and must be recovered first",
        )
    if req.processing_status == "terminated" or req.status not in ("pending_manager", "pending_hr"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Request is not awaiting approval (status={req.status})",
        )

    employee = (
        await session.execute(select(User).where(User.id == req.employee_id))
    ).scalar_one()

    if req.status == "pending_manager":
        if not await is_manager_of_employee(session, actor, employee):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Actor is not an authorized Level-1 manager for this request",
            )
        step_order = 1
        step_role = "manager"
    else:
        if not await is_hr_for_department(
            session, actor, req.department_id, requester_id=req.employee_id
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Actor is not an authorized Level-2 HR approver for this department",
            )
        step_order = 2
        step_role = "hr"

    step = (
        await session.execute(
            select(RequestApproval).where(
                RequestApproval.request_id == req.id,
                RequestApproval.step_order == step_order,
            )
        )
    ).scalar_one_or_none()
    if step is None:
        step = RequestApproval(
            request_id=req.id,
            step_order=step_order,
            approver_role=step_role,
            approver_id=actor.id,
            decision="pending",
            created_at=now,
        )
        session.add(step)

    step.approver_id = actor.id
    step.decision = "approved" if approve else "rejected"
    step.comment = comment
    step.decided_at = now

    if not approve:
        req.status = "rejected"
        if req.request_type == "leave" and balance is not None and req.workdays > 0:
            release = min(balance.pending_days, req.workdays)
            balance.pending_days -= release
            balance.version += 1
            balance.updated_at = now
    else:
        if req.request_type == "leave" and step_order == 1:
            req.status = "pending_hr"
            # Evaluate L2 HR blocking (e.g. HR missing/inactive/self-conflict)
            calendar_map = await load_calendar_map(session, req.start_date, req.end_date)
            active_rule = await load_active_policy_rule(session, "leave", req.start_date)
            b_reason, b_detail, l2_hr = await evaluate_request_blocking(
                session,
                request_type="leave",
                status_stage="pending_hr",
                employee=employee,
                start_date=req.start_date,
                end_date=req.end_date,
                calendar_map=calendar_map,
                active_rule=active_rule,
                balance=balance,
            )
            if b_reason is not None:
                mark_request_blocked(req, b_reason, b_detail or b_reason, now)
            elif l2_hr is not None:
                l2_step = (
                    await session.execute(
                        select(RequestApproval).where(
                            RequestApproval.request_id == req.id,
                            RequestApproval.step_order == 2,
                        )
                    )
                ).scalar_one_or_none()
                if l2_step is not None:
                    l2_step.approver_id = l2_hr.id
        else:
            req.status = "approved"
            if req.request_type == "leave" and balance is not None and req.workdays > 0:
                deduct = min(balance.pending_days, req.workdays)
                balance.pending_days -= deduct
                balance.used_days += req.workdays
                balance.version += 1
                balance.updated_at = now

    meeting_reschedule_reminders: list[dict[str, str]] = []
    if req.status == "approved" and req.request_type == "leave":
        leave_start_utc = datetime(
            req.start_date.year, req.start_date.month, req.start_date.day, 0, 0, tzinfo=BIZ_TZ
        )
        leave_end_utc = datetime(
            req.end_date.year, req.end_date.month, req.end_date.day, 0, 0, tzinfo=BIZ_TZ
        ) + timedelta(days=1)
        mtg_ids = list(
            (
                await session.execute(
                    select(MeetingParticipant.meeting_id).where(
                        MeetingParticipant.user_id == req.employee_id
                    )
                )
            )
            .scalars()
            .all()
        )
        if mtg_ids:
            overlapping = (
                await session.execute(
                    select(Meeting)
                    .where(
                        Meeting.id.in_(mtg_ids),
                        Meeting.status == "scheduled",
                        Meeting.start_at < leave_end_utc,
                        Meeting.end_at > leave_start_utc,
                    )
                    .order_by(Meeting.start_at.asc())
                )
            ).scalars().all()
            meeting_reschedule_reminders = [
                {
                    "meeting_id": m.id,
                    "title": m.title,
                    "start_at": m.start_at.isoformat(),
                    "end_at": m.end_at.isoformat(),
                    "action_hint": (
                        "meeting.move" if m.organizer_id == req.employee_id else "reschedule.request"
                    ),
                }
                for m in overlapping
            ]

    req.version += 1
    req.updated_at = now

    session.add(
        AuditLog(
            actor_id=actor.id,
            action=action.action_type,
            resource_type="request",
            resource_id=req.id,
            detail_json={
                "step_order": step_order,
                "decision": step.decision,
                "new_status": req.status,
                "processing_status": req.processing_status,
                "blocked_reason": req.blocked_reason,
                "meeting_reschedule_reminders": meeting_reschedule_reminders,
            },
            created_at=now,
        )
    )
    return {
        "action_type": action.action_type,
        "request_id": req.id,
        "status": req.status,
        "processing_status": req.processing_status,
        "blocked_reason": req.blocked_reason,
        "step_order": step_order,
        "meeting_reschedule_reminders": meeting_reschedule_reminders,
    }


async def _execute_meeting_create(
    session: AsyncSession,
    action: PendingAction,
    actor: User,
    now: datetime,
) -> dict[str, Any]:
    snap = action.snapshot_json
    title = str(snap.get("title", "")).strip()
    if not title:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Meeting title is required",
        )
    start_at = _parse_iso_dt(str(snap["start_at"]), field="start_at")
    end_at = _parse_iso_dt(str(snap["end_at"]), field="end_at")
    location = str(snap.get("location", "")).strip() or None
    participant_ids = sorted(set(snap.get("participant_ids", [])) | {actor.id})

    # Lock order: 2. calendar_locks(user_id ASC) -> 4. requests -> 5. meetings
    await _lock_calendar_users(session, set(participant_ids))
    existing_reqs = await _load_existing_requests_for_users(
        session, set(participant_ids), for_update=True
    )
    existing_mtgs = await _load_existing_meetings_for_users(
        session, set(participant_ids), for_update=True
    )

    biz_date = start_at.astimezone(BIZ_TZ).date()
    calendar_map = await load_calendar_map(
        session,
        biz_date - timedelta(days=1),
        biz_date + timedelta(days=1),
    )

    report = ConflictService.evaluate_meeting(
        start_at=start_at,
        end_at=end_at,
        participant_ids=participant_ids,
        calendar_map=calendar_map,
        existing_meetings=existing_mtgs,
        existing_requests=existing_reqs,
    )
    _raise_if_blocked_conflict(report)

    mtg_id = f"MTG-{uuid.uuid4().hex[:12].upper()}"
    mtg = Meeting(
        id=mtg_id,
        title=title,
        organizer_id=actor.id,
        start_at=start_at,
        end_at=end_at,
        location=location,
        status="scheduled",
        version=1,
        created_at=now,
        updated_at=now,
    )
    session.add(mtg)
    await session.flush()

    for uid in participant_ids:
        session.add(MeetingParticipant(meeting_id=mtg.id, user_id=uid, rsvp_status="accepted"))

    session.add(
        AuditLog(
            actor_id=actor.id,
            action="meeting.create",
            resource_type="meeting",
            resource_id=mtg.id,
            detail_json={"participant_ids": participant_ids},
            created_at=now,
        )
    )
    return {
        "action_type": action.action_type,
        "meeting_id": mtg.id,
        "status": mtg.status,
        "conflicts": report.to_dict(),
    }


async def _execute_meeting_move(
    session: AsyncSession,
    action: PendingAction,
    actor: User,
    now: datetime,
) -> dict[str, Any]:
    snap = action.snapshot_json
    meeting_id = str(action.target_id or snap.get("meeting_id", ""))
    new_start = _parse_iso_dt(str(snap["start_at"]), field="start_at")
    new_end = _parse_iso_dt(str(snap["end_at"]), field="end_at")

    part_ids = set(
        (
            await session.execute(
                select(MeetingParticipant.user_id).where(
                    MeetingParticipant.meeting_id == meeting_id
                )
            )
        )
        .scalars()
        .all()
    )
    mtg_peek = (
        await session.execute(select(Meeting).where(Meeting.id == meeting_id))
    ).scalar_one_or_none()
    if mtg_peek is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Meeting not found")
    if mtg_peek.organizer_id != actor.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the meeting organizer can move this meeting",
        )

    part_ids.add(mtg_peek.organizer_id)

    # Lock order: 2. calendar_locks -> 4. requests -> 5. meetings
    await _lock_calendar_users(session, part_ids)
    existing_reqs = await _load_existing_requests_for_users(session, part_ids, for_update=True)
    existing_mtgs = await _load_existing_meetings_for_users(session, part_ids, for_update=True)

    mtg = (
        await session.execute(select(Meeting).where(Meeting.id == meeting_id).with_for_update())
    ).scalar_one()
    if action.expected_version is not None and mtg.version != action.expected_version:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Meeting version mismatch")
    if mtg.status != "scheduled":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot move meeting in status {mtg.status}",
        )

    biz_date = new_start.astimezone(BIZ_TZ).date()
    calendar_map = await load_calendar_map(
        session,
        biz_date - timedelta(days=1),
        biz_date + timedelta(days=1),
    )
    report = ConflictService.evaluate_meeting(
        start_at=new_start,
        end_at=new_end,
        participant_ids=sorted(part_ids),
        calendar_map=calendar_map,
        existing_meetings=existing_mtgs,
        existing_requests=existing_reqs,
        exclude_meeting_id=mtg.id,
    )
    _raise_if_blocked_conflict(report)

    mtg.start_at = new_start
    mtg.end_at = new_end
    mtg.version += 1
    mtg.updated_at = now

    session.add(
        AuditLog(
            actor_id=actor.id,
            action="meeting.move",
            resource_type="meeting",
            resource_id=mtg.id,
            detail_json={"start_at": new_start.isoformat(), "end_at": new_end.isoformat()},
            created_at=now,
        )
    )
    return {
        "action_type": action.action_type,
        "meeting_id": mtg.id,
        "version": mtg.version,
        "conflicts": report.to_dict(),
    }


async def _execute_meeting_cancel(
    session: AsyncSession,
    action: PendingAction,
    actor: User,
    now: datetime,
) -> dict[str, Any]:
    meeting_id = str(action.target_id or action.snapshot_json.get("meeting_id", ""))
    mtg_peek = (
        await session.execute(select(Meeting).where(Meeting.id == meeting_id))
    ).scalar_one_or_none()
    if mtg_peek is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Meeting not found")
    if mtg_peek.organizer_id != actor.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the meeting organizer can cancel this meeting",
        )

    part_ids = set(
        (
            await session.execute(
                select(MeetingParticipant.user_id).where(
                    MeetingParticipant.meeting_id == meeting_id
                )
            )
        )
        .scalars()
        .all()
    )
    part_ids.add(mtg_peek.organizer_id)

    # Lock order: 2. calendar_locks -> 5. meetings -> 6. reschedule_requests
    await _lock_calendar_users(session, part_ids)
    mtg = (
        await session.execute(select(Meeting).where(Meeting.id == meeting_id).with_for_update())
    ).scalar_one()
    if action.expected_version is not None and mtg.version != action.expected_version:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Meeting version mismatch")
    if mtg.status != "scheduled":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Meeting is already {mtg.status}",
        )

    reschedules = (
        await session.execute(
            select(RescheduleRequest)
            .where(
                RescheduleRequest.meeting_id == mtg.id,
                RescheduleRequest.status == "pending",
            )
            .order_by(RescheduleRequest.id.asc())
            .with_for_update()
        )
    ).scalars().all()
    for rr in reschedules:
        rr.status = "expired"
        rr.version += 1
        rr.updated_at = now

    mtg.status = "cancelled"
    mtg.version += 1
    mtg.updated_at = now

    session.add(
        AuditLog(
            actor_id=actor.id,
            action="meeting.cancel",
            resource_type="meeting",
            resource_id=mtg.id,
            detail_json={"expired_reschedules": len(reschedules)},
            created_at=now,
        )
    )
    return {"action_type": action.action_type, "meeting_id": mtg.id, "status": mtg.status}


async def _execute_reschedule_request(
    session: AsyncSession,
    action: PendingAction,
    actor: User,
    now: datetime,
) -> dict[str, Any]:
    snap = action.snapshot_json
    meeting_id = str(action.target_id or snap.get("meeting_id", ""))
    proposed_start = _parse_iso_dt(str(snap["proposed_start_at"]), field="proposed_start_at")
    proposed_end = _parse_iso_dt(str(snap["proposed_end_at"]), field="proposed_end_at")
    reason = str(snap.get("reason", "")).strip() or None

    mtg_peek = (
        await session.execute(select(Meeting).where(Meeting.id == meeting_id))
    ).scalar_one_or_none()
    if mtg_peek is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Meeting not found")

    part_ids = set(
        (
            await session.execute(
                select(MeetingParticipant.user_id).where(
                    MeetingParticipant.meeting_id == meeting_id
                )
            )
        )
        .scalars()
        .all()
    )
    if actor.id not in part_ids:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only meeting participants can request a reschedule",
        )

    # Lock order: 2. calendar_locks -> 5. meetings
    await _lock_calendar_users(session, part_ids | {mtg_peek.organizer_id})
    mtg = (
        await session.execute(select(Meeting).where(Meeting.id == meeting_id).with_for_update())
    ).scalar_one()
    if mtg.status != "scheduled":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot reschedule meeting in status {mtg.status}",
        )

    rr_id = f"RSR-{uuid.uuid4().hex[:12].upper()}"
    rr = RescheduleRequest(
        id=rr_id,
        meeting_id=mtg.id,
        requester_id=actor.id,
        organizer_id=mtg.organizer_id,
        proposed_start_at=proposed_start,
        proposed_end_at=proposed_end,
        reason=reason,
        status="pending",
        version=1,
        created_at=now,
        updated_at=now,
    )
    session.add(rr)
    session.add(
        AuditLog(
            actor_id=actor.id,
            action="reschedule.request",
            resource_type="reschedule_request",
            resource_id=rr.id,
            detail_json={"meeting_id": mtg.id},
            created_at=now,
        )
    )
    return {
        "action_type": action.action_type,
        "reschedule_request_id": rr.id,
        "meeting_id": mtg.id,
        "status": rr.status,
    }


async def _execute_reschedule_decision(
    session: AsyncSession,
    action: PendingAction,
    actor: User,
    now: datetime,
    *,
    accept: bool,
) -> dict[str, Any]:
    rr_id = str(action.target_id or action.snapshot_json.get("reschedule_request_id", ""))
    rr_peek = (
        await session.execute(select(RescheduleRequest).where(RescheduleRequest.id == rr_id))
    ).scalar_one_or_none()
    if rr_peek is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Reschedule request not found",
        )
    if rr_peek.organizer_id != actor.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the meeting organizer can respond to reschedule requests",
        )

    part_ids = set(
        (
            await session.execute(
                select(MeetingParticipant.user_id).where(
                    MeetingParticipant.meeting_id == rr_peek.meeting_id
                )
            )
        )
        .scalars()
        .all()
    )
    part_ids.add(rr_peek.organizer_id)

    # Lock order: 2. calendar_locks -> 4. requests -> 5. meetings -> 6. reschedule_requests
    await _lock_calendar_users(session, part_ids)
    existing_reqs = await _load_existing_requests_for_users(session, part_ids, for_update=True)
    existing_mtgs = await _load_existing_meetings_for_users(session, part_ids, for_update=True)
    mtg = (
        await session.execute(
            select(Meeting).where(Meeting.id == rr_peek.meeting_id).with_for_update()
        )
    ).scalar_one()
    rr = (
        await session.execute(
            select(RescheduleRequest).where(RescheduleRequest.id == rr_id).with_for_update()
        )
    ).scalar_one()

    if action.expected_version is not None and rr.version != action.expected_version:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Reschedule request version mismatch",
        )
    if rr.status != "pending":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Reschedule request is already {rr.status}",
        )

    if accept:
        if mtg.status != "scheduled":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Meeting is no longer scheduled ({mtg.status})",
            )
        biz_date = rr.proposed_start_at.astimezone(BIZ_TZ).date()
        calendar_map = await load_calendar_map(
            session,
            biz_date - timedelta(days=1),
            biz_date + timedelta(days=1),
        )
        report = ConflictService.evaluate_meeting(
            start_at=rr.proposed_start_at,
            end_at=rr.proposed_end_at,
            participant_ids=sorted(part_ids),
            calendar_map=calendar_map,
            existing_meetings=existing_mtgs,
            existing_requests=existing_reqs,
            exclude_meeting_id=mtg.id,
        )
        _raise_if_blocked_conflict(report)

        mtg.start_at = rr.proposed_start_at
        mtg.end_at = rr.proposed_end_at
        mtg.version += 1
        mtg.updated_at = now
        rr.status = "accepted"
    else:
        rr.status = "rejected"

    rr.version += 1
    rr.updated_at = now

    session.add(
        AuditLog(
            actor_id=actor.id,
            action=action.action_type,
            resource_type="reschedule_request",
            resource_id=rr.id,
            detail_json={"meeting_id": mtg.id, "status": rr.status},
            created_at=now,
        )
    )
    return {
        "action_type": action.action_type,
        "reschedule_request_id": rr.id,
        "meeting_id": mtg.id,
        "status": rr.status,
    }


async def _resolve_once(
    session: AsyncSession,
    *,
    action_id: str,
    actor: User,
    decision: Literal["confirm", "reject"],
    idempotency_key: str,
    clock: Clock,
) -> tuple[dict[str, Any], bool]:
    """Run a single transactional resolution attempt. Returns (result_payload, is_expired)."""
    now = clock.now_utc()

    # Step 1 of lock order: lock pending_actions row first
    action = (
        await session.execute(
            select(PendingAction).where(PendingAction.id == action_id).with_for_update()
        )
    ).scalar_one_or_none()
    if action is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Pending action not found",
        )
    if action.actor_id != actor.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Pending action belongs to another user",
        )

    # Idempotency check on this action itself
    if action.idempotency_key == idempotency_key and action.result_json is not None:
        return dict(action.result_json), False

    # Idempotency check across actor's other actions with the same key
    existing_idem = (
        await session.execute(
            select(PendingAction).where(
                PendingAction.actor_id == actor.id,
                PendingAction.idempotency_key == idempotency_key,
            )
        )
    ).scalar_one_or_none()
    if existing_idem is not None:
        if (
            existing_idem.action_type == action.action_type
            and existing_idem.payload_hash == action.payload_hash
            and existing_idem.result_json is not None
        ):
            return dict(existing_idem.result_json), False
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Idempotency-Key already used with a different action or payload",
        )

    if action.status == "expired":
        return {}, True
    if action.status != "pending":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Action is already resolved with status {action.status}",
        )

    if action.expires_at <= now:
        action.status = "expired"
        action.updated_at = now
        return {}, True

    if decision == "reject":
        result = {
            "action_id": action.id,
            "action_type": action.action_type,
            "status": "rejected",
        }
        action.status = "rejected"
        action.idempotency_key = idempotency_key
        action.result_json = result
        action.resolved_at = now
        action.updated_at = now
        session.add(
            AuditLog(
                actor_id=actor.id,
                action=f"{action.action_type}.rejected",
                resource_type="pending_action",
                resource_id=action.id,
                detail_json={"decision": "reject"},
                created_at=now,
            )
        )
        return result, False

    # Reload actor attached to this session
    db_actor = (
        await session.execute(
            select(User)
            .options(selectinload(User.department))
            .where(User.id == actor.id)
        )
    ).scalar_one()

    handlers = {
        "leave.submit": lambda: _execute_leave_submit(session, action, db_actor, now),
        "trip.submit": lambda: _execute_trip_submit(session, action, db_actor, now),
        "request.withdraw": lambda: _execute_request_withdraw(session, action, db_actor, now),
        "approval.approve": lambda: _execute_approval_decision(
            session, action, db_actor, now, approve=True
        ),
        "approval.reject": lambda: _execute_approval_decision(
            session, action, db_actor, now, approve=False
        ),
        "meeting.create": lambda: _execute_meeting_create(session, action, db_actor, now),
        "meeting.move": lambda: _execute_meeting_move(session, action, db_actor, now),
        "meeting.cancel": lambda: _execute_meeting_cancel(session, action, db_actor, now),
        "reschedule.request": lambda: _execute_reschedule_request(session, action, db_actor, now),
        "reschedule.accept": lambda: _execute_reschedule_decision(
            session, action, db_actor, now, accept=True
        ),
        "reschedule.reject": lambda: _execute_reschedule_decision(
            session, action, db_actor, now, accept=False
        ),
    }

    handler = handlers.get(action.action_type)
    if handler is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Unsupported action_type: {action.action_type}",
        )

    exec_result = await handler()
    receipt = {
        "action_id": action.id,
        "idempotency_key": idempotency_key,
        "resolved_at": now.isoformat(),
        **exec_result,
    }
    action.status = "confirmed"
    action.idempotency_key = idempotency_key
    action.result_json = receipt
    action.resolved_at = now
    action.updated_at = now
    return receipt, False


async def resolve_pending_action(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    action_id: str,
    actor: User,
    decision: Literal["confirm", "reject"],
    idempotency_key: str,
    clock: Clock = default_clock,
) -> dict[str, Any]:
    """Resolve a pending action inside a strict-lock-order InnoDB transaction (deadlock retry <= 1)."""
    if not idempotency_key or len(idempotency_key) > 128:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Valid Idempotency-Key header is required",
        )

    for attempt in range(MAX_DEADLOCK_RETRIES + 1):
        try:
            async with session_factory() as session, session.begin():
                result, is_expired = await _resolve_once(
                    session,
                    action_id=action_id,
                    actor=actor,
                    decision=decision,
                    idempotency_key=idempotency_key,
                    clock=clock,
                )
            if is_expired:
                raise HTTPException(
                    status_code=status.HTTP_410_GONE,
                    detail="Pending action has expired",
                )
            return result
        except IntegrityError as exc:
            # Handle race condition on uq_pending_actions_actor_idem
            if "uq_pending_actions_actor_idem" in str(exc):
                async with session_factory() as check_session:
                    existing = (
                        await check_session.execute(
                            select(PendingAction).where(
                                PendingAction.actor_id == actor.id,
                                PendingAction.idempotency_key == idempotency_key,
                            )
                        )
                    ).scalar_one_or_none()
                    current = (
                        await check_session.execute(
                            select(PendingAction).where(PendingAction.id == action_id)
                        )
                    ).scalar_one_or_none()
                    if (
                        existing is not None
                        and current is not None
                        and existing.action_type == current.action_type
                        and existing.payload_hash == current.payload_hash
                        and existing.result_json is not None
                    ):
                        return dict(existing.result_json)
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Idempotency-Key conflict",
                ) from exc
            raise
        except DBAPIError as exc:
            if _is_deadlock(exc) and attempt < MAX_DEADLOCK_RETRIES:
                continue
            raise

    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Transaction failed after deadlock retry",
    )
