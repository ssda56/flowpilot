from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from fastapi import Request as FastAPIRequest
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.deps import (
    ClockDep,
    CsrfSessionDep,
    CurrentUserDep,
    DbSessionDep,
    require_roles,
)
from backend.app.db.models import (
    Draft,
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
    CostItem,
    DomainValidationError,
    check_arrival,
    find_common_slots,
    sum_costs,
    to_money,
)
from backend.app.domain.conflicts import (
    ConflictService,
    ExistingMeetingSpan,
    ExistingRequestSpan,
    date_range_to_utc_interval,
)
from backend.app.services.actions import (
    create_pending_action,
    resolve_pending_action,
)
from backend.app.services.blocking import (
    load_active_policy_rule,
    load_calendar_map,
    recover_blocked_request,
    terminate_blocked_request,
)
from backend.app.services.rbac import (
    get_hr_scope_department_ids,
    get_managed_department_ids,
    get_user_roles,
)

router = APIRouter(prefix="/api", tags=["oa"])

ApproverDep = Annotated[User, Depends(require_roles("manager", "hr"))]


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class ActionCreateRequest(BaseModel):
    action_type: str
    snapshot_json: dict[str, Any] = Field(default_factory=dict)
    target_type: str | None = None
    target_id: str | None = None
    expected_version: int | None = None
    policy_version: str | None = None
    run_id: str | None = None


class ActionResolveRequest(BaseModel):
    decision: Literal["confirm", "reject"] = "confirm"


class CalendarSlotsRequest(BaseModel):
    participant_ids: list[str] = Field(min_length=1)
    start_date: date
    end_date: date
    duration_minutes: int = Field(ge=15, le=180)
    max_results: int = Field(default=3, ge=1, le=3)


class TripCostItemInput(BaseModel):
    name: str
    amount: Decimal | str | int | float


class TripPreviewRequest(BaseModel):
    start_date: date
    end_date: date
    departure_city: str = ""
    destination_city: str = ""
    hotel_nights: int | None = None
    hotel_unit_price: Decimal | str | int | float = Decimal("0.00")
    daily_allowance: Decimal | str | int | float | None = None
    cost_items: list[TripCostItemInput] = Field(default_factory=list)
    budget_limit: Decimal | str | int | float | None = None
    transport_arrival_at: datetime | None = None
    transport_return_at: datetime | None = None
    destination_meeting_start_at: datetime | None = None
    commute_minutes: int = Field(default=0, ge=0)


class DraftCreateRequest(BaseModel):
    draft_type: Literal["leave", "trip", "meeting"]
    payload_json: dict[str, Any] = Field(default_factory=dict)


class DraftPatchRequest(BaseModel):
    payload_json: dict[str, Any] | None = None
    status: Literal["active", "submitted", "discarded"] | None = None
    expected_version: int | None = None


class TerminateRequestBody(BaseModel):
    reason_note: str = "maintenance_termination"


# ---------------------------------------------------------------------------
# Serializers
# ---------------------------------------------------------------------------


def _serialize_request(
    req: Request,
    approvals: list[RequestApproval] | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": req.id,
        "request_type": req.request_type,
        "employee_id": req.employee_id,
        "department_id": req.department_id,
        "status": req.status,
        "processing_status": req.processing_status,
        "blocked_reason": req.blocked_reason,
        "blocked_at": req.blocked_at.isoformat() if req.blocked_at else None,
        "blocked_detail": req.blocked_detail,
        "start_date": req.start_date.isoformat(),
        "end_date": req.end_date.isoformat(),
        "workdays": req.workdays,
        "reason": req.reason,
        "departure_city": req.departure_city,
        "destination_city": req.destination_city,
        "transport_arrival_at": (
            req.transport_arrival_at.isoformat() if req.transport_arrival_at else None
        ),
        "transport_return_at": (
            req.transport_return_at.isoformat() if req.transport_return_at else None
        ),
        "estimated_cost": str(req.estimated_cost),
        "budget_limit": str(req.budget_limit) if req.budget_limit is not None else None,
        "policy_version": req.policy_version,
        "version": req.version,
        "created_at": req.created_at.isoformat(),
        "updated_at": req.updated_at.isoformat(),
    }
    if approvals is not None:
        data["approvals"] = [
            {
                "step_order": a.step_order,
                "approver_role": a.approver_role,
                "approver_id": a.approver_id,
                "decision": a.decision,
                "comment": a.comment,
                "decided_at": a.decided_at.isoformat() if a.decided_at else None,
            }
            for a in sorted(approvals, key=lambda item: item.step_order)
        ]
    return data


def _serialize_action(action: PendingAction) -> dict[str, Any]:
    return {
        "id": action.id,
        "run_id": action.run_id,
        "actor_id": action.actor_id,
        "action_type": action.action_type,
        "target_type": action.target_type,
        "target_id": action.target_id,
        "expected_version": action.expected_version,
        "policy_version": action.policy_version,
        "snapshot_json": action.snapshot_json,
        "status": action.status,
        "idempotency_key": action.idempotency_key,
        "result_json": action.result_json,
        "expires_at": action.expires_at.isoformat(),
        "resolved_at": action.resolved_at.isoformat() if action.resolved_at else None,
        "created_at": action.created_at.isoformat(),
        "updated_at": action.updated_at.isoformat(),
    }


def _serialize_draft(draft: Draft) -> dict[str, Any]:
    return {
        "id": draft.id,
        "user_id": draft.user_id,
        "draft_type": draft.draft_type,
        "payload_json": draft.payload_json,
        "status": draft.status,
        "version": draft.version,
        "created_at": draft.created_at.isoformat(),
        "updated_at": draft.updated_at.isoformat(),
    }


# ---------------------------------------------------------------------------
# 1. Leave Balance & Requests
# ---------------------------------------------------------------------------


@router.get("/me/leave-balance")
async def get_my_leave_balance(
    user: CurrentUserDep,
    db: DbSessionDep,
    year: Annotated[int, Query(ge=2020, le=2100)] = 2027,
) -> dict[str, Any]:
    bal = (
        await db.execute(
            select(LeaveBalance).where(
                LeaveBalance.employee_id == user.id,
                LeaveBalance.year == year,
            )
        )
    ).scalar_one_or_none()
    if bal is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Leave balance not found for year {year}",
        )
    return {
        "employee_id": bal.employee_id,
        "year": bal.year,
        "total_days": bal.total_days,
        "used_days": bal.used_days,
        "pending_days": bal.pending_days,
        "remaining_days": bal.total_days - bal.used_days - bal.pending_days,
        "version": bal.version,
        "updated_at": bal.updated_at.isoformat(),
    }


@router.get("/requests")
async def list_my_requests(
    user: CurrentUserDep,
    db: DbSessionDep,
    request_type: Annotated[str | None, Query()] = None,
    req_status: Annotated[str | None, Query(alias="status")] = None,
) -> dict[str, Any]:
    stmt = (
        select(Request)
        .where(Request.employee_id == user.id)
        .order_by(Request.created_at.desc())
    )
    if request_type:
        stmt = stmt.where(Request.request_type == request_type)
    if req_status:
        stmt = stmt.where(Request.status == req_status)
    rows = list((await db.execute(stmt)).scalars().all())
    return {"items": [_serialize_request(r) for r in rows]}


@router.get("/requests/{request_id}")
async def get_request_detail(
    request_id: str,
    user: CurrentUserDep,
    db: DbSessionDep,
) -> dict[str, Any]:
    req = (
        await db.execute(select(Request).where(Request.id == request_id))
    ).scalar_one_or_none()
    if req is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Request not found")

    approvals = list(
        (
            await db.execute(
                select(RequestApproval).where(RequestApproval.request_id == req.id)
            )
        )
        .scalars()
        .all()
    )

    allowed = req.employee_id == user.id or any(a.approver_id == user.id for a in approvals)
    if not allowed:
        roles = await get_user_roles(db, user)
        if "admin" in roles or "manager" in roles and req.department_id in set(
            await get_managed_department_ids(db, user.id)
        ) or "hr" in roles and req.department_id in set(
            await get_hr_scope_department_ids(db, user.id)
        ):
            allowed = True

    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not authorized to view this request",
        )

    return _serialize_request(req, approvals=approvals)


@router.post("/requests/{request_id}/recover")
async def recover_request_endpoint(
    request_id: str,
    fastapi_req: FastAPIRequest,
    user_session: CsrfSessionDep,
    db: DbSessionDep,
    clock: ClockDep,
) -> dict[str, Any]:
    actor = user_session.user
    await db.close()
    return await recover_blocked_request(
        fastapi_req.app.state.session_factory,
        request_id=request_id,
        actor=actor,
        clock=clock,
    )


@router.post("/requests/{request_id}/terminate")
async def terminate_request_endpoint(
    request_id: str,
    body: TerminateRequestBody,
    fastapi_req: FastAPIRequest,
    user_session: CsrfSessionDep,
    db: DbSessionDep,
    clock: ClockDep,
) -> dict[str, Any]:
    actor = user_session.user
    await db.close()
    return await terminate_blocked_request(
        fastapi_req.app.state.session_factory,
        request_id=request_id,
        actor=actor,
        reason_note=body.reason_note,
        clock=clock,
    )


# ---------------------------------------------------------------------------
# 2. Approvals & Inbox
# ---------------------------------------------------------------------------


async def _query_pending_approvals_for_actor(
    db: AsyncSession,
    actor: User,
) -> list[dict[str, Any]]:
    roles = await get_user_roles(db, actor)
    managed_depts = set(await get_managed_department_ids(db, actor.id))
    hr_depts = set(await get_hr_scope_department_ids(db, actor.id))

    candidates = list(
        (
            await db.execute(
                select(Request)
                .where(
                    Request.status.in_(("pending_manager", "pending_hr")),
                    Request.processing_status == "normal",
                    Request.employee_id != actor.id,
                )
                .order_by(Request.created_at.asc())
            )
        )
        .scalars()
        .all()
    )

    emp_ids = {r.employee_id for r in candidates}
    emp_map: dict[str, User] = {}
    if emp_ids:
        emps = (await db.execute(select(User).where(User.id.in_(emp_ids)))).scalars().all()
        emp_map = {e.id: e for e in emps}

    items: list[dict[str, Any]] = []
    for req in candidates:
        emp = emp_map.get(req.employee_id)
        item_data = _serialize_request(req)
        item_data["employee_name"] = emp.display_name if emp else req.employee_id
        if req.status == "pending_manager" and "manager" in roles:
            if (emp and emp.manager_id == actor.id) or req.department_id in managed_depts:
                items.append(item_data)
        elif req.status == "pending_hr" and "hr" in roles and req.department_id in hr_depts:
            items.append(item_data)
    return items


@router.get("/approvals/pending")
async def list_pending_approvals(
    actor: ApproverDep,
    db: DbSessionDep,
) -> dict[str, Any]:
    items = await _query_pending_approvals_for_actor(db, actor)
    return {"items": items}


@router.get("/inbox")
async def get_inbox(
    user: CurrentUserDep,
    db: DbSessionDep,
) -> dict[str, Any]:
    pending_approvals = await _query_pending_approvals_for_actor(db, user)

    reschedules = list(
        (
            await db.execute(
                select(RescheduleRequest)
                .where(
                    RescheduleRequest.organizer_id == user.id,
                    RescheduleRequest.status == "pending",
                )
                .order_by(RescheduleRequest.created_at.asc())
            )
        )
        .scalars()
        .all()
    )

    actions = list(
        (
            await db.execute(
                select(PendingAction)
                .where(
                    PendingAction.actor_id == user.id,
                    PendingAction.status == "pending",
                )
                .order_by(PendingAction.created_at.desc())
            )
        )
        .scalars()
        .all()
    )

    roles = await get_user_roles(db, user)
    managed_depts = set(await get_managed_department_ids(db, user.id))
    hr_depts = set(await get_hr_scope_department_ids(db, user.id))
    blocked_rows = list(
        (
            await db.execute(
                select(Request)
                .where(Request.processing_status == "blocked")
                .order_by(Request.blocked_at.desc())
            )
        )
        .scalars()
        .all()
    )
    blocked_items: list[dict[str, Any]] = []
    for req in blocked_rows:
        if (
            req.employee_id == user.id
            or ("manager" in roles and req.department_id in managed_depts)
            or ("hr" in roles and req.department_id in hr_depts)
            or "admin" in roles
        ):
            blocked_items.append(_serialize_request(req))

    return {
        "pending_approvals": pending_approvals,
        "blocked_requests": blocked_items,
        "pending_reschedule_requests": [
            {
                "id": rr.id,
                "meeting_id": rr.meeting_id,
                "requester_id": rr.requester_id,
                "proposed_start_at": rr.proposed_start_at.isoformat(),
                "proposed_end_at": rr.proposed_end_at.isoformat(),
                "reason": rr.reason,
                "status": rr.status,
                "version": rr.version,
            }
            for rr in reschedules
        ],
        "pending_actions": [_serialize_action(a) for a in actions],
    }


# ---------------------------------------------------------------------------
# 3. Calendar Events, Common Slots, & Trip Preview
# ---------------------------------------------------------------------------


@router.get("/calendar/events")
async def get_calendar_events(
    user: CurrentUserDep,
    db: DbSessionDep,
    start_date: Annotated[date, Query()],
    end_date: Annotated[date, Query()],
    user_id: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    if start_date > end_date:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="start_date must be on or before end_date",
        )

    target_user_id = user_id or user.id
    is_self = target_user_id == user.id

    target_user = (
        await db.execute(select(User).where(User.id == target_user_id))
    ).scalar_one_or_none()
    if target_user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    visibility = "title_visible" if is_self else target_user.calendar_visibility
    window_start_utc, window_end_utc = date_range_to_utc_interval(start_date, end_date)

    events: list[dict[str, Any]] = []
    if visibility == "private":
        return {"user_id": target_user_id, "visibility": visibility, "events": []}

    # Meetings
    mtg_ids = list(
        (
            await db.execute(
                select(MeetingParticipant.meeting_id).where(
                    MeetingParticipant.user_id == target_user_id
                )
            )
        )
        .scalars()
        .all()
    )
    if mtg_ids:
        mtgs = (
            await db.execute(
                select(Meeting)
                .where(
                    Meeting.id.in_(mtg_ids),
                    Meeting.status == "scheduled",
                    Meeting.start_at < window_end_utc,
                    Meeting.end_at > window_start_utc,
                )
                .order_by(Meeting.start_at.asc())
            )
        ).scalars().all()
        for m in mtgs:
            events.append(
                {
                    "event_type": "meeting" if is_self else "busy",
                    "id": m.id if is_self else None,
                    "title": m.title if visibility == "title_visible" else "忙碌",
                    "location": m.location if is_self else None,
                    "organizer_id": m.organizer_id if is_self else None,
                    "start_at": m.start_at.isoformat(),
                    "end_at": m.end_at.isoformat(),
                    "version": m.version if is_self else None,
                }
            )

    # Approved/pending leaves & trips
    reqs = (
        await db.execute(
            select(Request)
            .where(
                Request.employee_id == target_user_id,
                Request.status.in_(
                    ("pending_manager", "pending_hr", "approved") if is_self else ("approved",)
                ),
                Request.start_date <= end_date,
                Request.end_date >= start_date,
            )
            .order_by(Request.start_date.asc())
        )
    ).scalars().all()
    for r in reqs:
        r_start, r_end = date_range_to_utc_interval(r.start_date, r.end_date)
        events.append(
            {
                "event_type": r.request_type if is_self else "busy",
                "id": r.id if is_self else None,
                "title": (
                    f"{'年假' if r.request_type == 'leave' else '差旅'}：{r.reason}"
                    if is_self
                    else "忙碌"
                ),
                "status": r.status if is_self else None,
                "start_at": r_start.isoformat(),
                "end_at": r_end.isoformat(),
            }
        )

    return {"user_id": target_user_id, "visibility": visibility, "events": events}


@router.post("/calendar/slots")
async def compute_common_slots(
    body: CalendarSlotsRequest,
    user: CurrentUserDep,
    db: DbSessionDep,
    clock: ClockDep,
) -> dict[str, Any]:
    participant_ids = sorted(set(body.participant_ids) | {user.id})
    window_start_utc, window_end_utc = date_range_to_utc_interval(body.start_date, body.end_date)

    busy_intervals: list[tuple[datetime, datetime]] = []

    # 1. Scheduled meetings for all participants
    mtg_ids = list(
        (
            await db.execute(
                select(MeetingParticipant.meeting_id)
                .where(MeetingParticipant.user_id.in_(participant_ids))
                .distinct()
            )
        )
        .scalars()
        .all()
    )
    if mtg_ids:
        mtgs = (
            await db.execute(
                select(Meeting).where(
                    Meeting.id.in_(mtg_ids),
                    Meeting.status == "scheduled",
                    Meeting.start_at < window_end_utc,
                    Meeting.end_at > window_start_utc,
                )
            )
        ).scalars().all()
        for m in mtgs:
            busy_intervals.append((m.start_at, m.end_at))

    # 2. Approved leaves and trips (hard busy)
    reqs = (
        await db.execute(
            select(Request).where(
                Request.employee_id.in_(participant_ids),
                Request.status == "approved",
                Request.start_date <= body.end_date,
                Request.end_date >= body.start_date,
            )
        )
    ).scalars().all()
    for r in reqs:
        busy_intervals.append(date_range_to_utc_interval(r.start_date, r.end_date))

    calendar_map = await load_calendar_map(db, body.start_date, body.end_date)
    try:
        slots = find_common_slots(
            busy_intervals,
            body.start_date,
            body.end_date,
            body.duration_minutes,
            calendar_map,
            min_start_utc=clock.now_utc(),
            max_results=body.max_results,
        )
    except DomainValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    return {
        "participant_ids": participant_ids,
        "duration_minutes": body.duration_minutes,
        "slots": [
            {"start_at": s.start_at.isoformat(), "end_at": s.end_at.isoformat()} for s in slots
        ],
    }


@router.post("/trips/preview")
async def preview_trip(
    body: TripPreviewRequest,
    user: CurrentUserDep,
    db: DbSessionDep,
) -> dict[str, Any]:
    if body.start_date > body.end_date:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="start_date must be on or before end_date",
        )

    active_rule = await load_active_policy_rule(db, "trip", body.start_date)
    rule_vals = active_rule.rule_value_json if active_rule else {}

    trip_days = (body.end_date - body.start_date).days + 1
    hotel_nights = (
        body.hotel_nights if body.hotel_nights is not None else max(0, trip_days - 1)
    )
    daily_allowance = (
        body.daily_allowance
        if body.daily_allowance is not None
        else rule_vals.get("daily_allowance", "180.00")
    )

    try:
        hotel_unit_price = to_money(body.hotel_unit_price, field="hotel_unit_price")
        budget_limit = (
            to_money(body.budget_limit, field="budget_limit")
            if body.budget_limit is not None
            else None
        )
        cost_summary = sum_costs(
            [CostItem(name=i.name, amount=i.amount) for i in body.cost_items],
            hotel_nights=hotel_nights,
            hotel_unit_price=hotel_unit_price,
            daily_allowance=daily_allowance,
            trip_days=trip_days,
            budget_limit=budget_limit,
        )
    except DomainValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    hard_cap = Decimal(str(rule_vals.get("hard_budget_cap", "5000.00")))
    tier1 = set(rule_vals.get("tier1_cities", ["北京", "上海", "广州", "深圳"]))
    hotel_cap = Decimal(
        str(
            rule_vals.get("hotel_cap_tier1", "600.00")
            if body.destination_city in tier1
            else rule_vals.get("hotel_cap_other", "450.00")
        )
    )
    buffer_minutes = int(rule_vals.get("arrival_buffer_minutes", 30))

    existing_reqs_rows = (
        await db.execute(
            select(Request).where(
                Request.employee_id == user.id,
                Request.status.in_(("pending_manager", "pending_hr", "approved")),
            )
        )
    ).scalars().all()
    existing_reqs = [
        ExistingRequestSpan(
            id=r.id,
            request_type=r.request_type,  # type: ignore[arg-type]
            status=r.status,
            start_date=r.start_date,
            end_date=r.end_date,
            employee_id=r.employee_id,
        )
        for r in existing_reqs_rows
    ]

    mtg_ids = list(
        (
            await db.execute(
                select(MeetingParticipant.meeting_id).where(
                    MeetingParticipant.user_id == user.id
                )
            )
        )
        .scalars()
        .all()
    )
    existing_mtgs: list[ExistingMeetingSpan] = []
    if mtg_ids:
        mtgs = (
            await db.execute(
                select(Meeting).where(Meeting.id.in_(mtg_ids), Meeting.status == "scheduled")
            )
        ).scalars().all()
        existing_mtgs = [
            ExistingMeetingSpan(
                id=m.id,
                title=m.title,
                start_at=m.start_at,
                end_at=m.end_at,
                participant_ids=(user.id,),
            )
            for m in mtgs
        ]

    report = ConflictService.evaluate_trip(
        start_date=body.start_date,
        end_date=body.end_date,
        estimated_cost=cost_summary.grand_total,
        hard_budget_cap=hard_cap,
        budget_limit=budget_limit,
        hotel_unit_price=hotel_unit_price if hotel_nights > 0 else None,
        hotel_cap=hotel_cap if hotel_nights > 0 else None,
        existing_requests=existing_reqs,
        existing_meetings=existing_mtgs,
        transport_arrival_at=body.transport_arrival_at,
        transport_return_at=body.transport_return_at,
        destination_meeting_start_at=body.destination_meeting_start_at,
        commute_minutes=body.commute_minutes,
        arrival_buffer_minutes=buffer_minutes,
    )

    arrival_check: dict[str, Any] | None = None
    if body.transport_arrival_at and body.destination_meeting_start_at:
        res = check_arrival(
            body.transport_arrival_at,
            body.destination_meeting_start_at,
            commute_minutes=body.commute_minutes,
            buffer_minutes=buffer_minutes,
        )
        arrival_check = {
            "is_late_risk": res.is_late_risk,
            "is_hard_late": res.is_hard_late,
            "slack_minutes": res.slack_minutes,
            "earliest_arrival_at_venue": res.earliest_arrival_at_venue.isoformat(),
            "buffer_minutes": res.buffer_minutes,
        }

    return {
        "trip_days": trip_days,
        "hotel_nights": hotel_nights,
        "costs": {
            "items_total": str(cost_summary.items_total),
            "hotel_total": str(cost_summary.hotel_total),
            "allowance_total": str(cost_summary.allowance_total),
            "grand_total": str(cost_summary.grand_total),
            "currency": cost_summary.currency,
            "hard_budget_cap": str(hard_cap),
            "hotel_cap": str(hotel_cap),
        },
        "arrival_check": arrival_check,
        "conflicts": report.to_dict(),
    }


# ---------------------------------------------------------------------------
# 4. Pending Actions (Snapshot & Transactional Resolve)
# ---------------------------------------------------------------------------


@router.post("/actions", status_code=status.HTTP_201_CREATED)
async def create_action_endpoint(
    body: ActionCreateRequest,
    user_session: CsrfSessionDep,
    db: DbSessionDep,
    clock: ClockDep,
) -> dict[str, Any]:
    action = await create_pending_action(
        db,
        actor=user_session.user,
        action_type=body.action_type,
        snapshot_json=body.snapshot_json,
        target_type=body.target_type,
        target_id=body.target_id,
        expected_version=body.expected_version,
        policy_version=body.policy_version,
        run_id=body.run_id,
        clock=clock,
    )
    return _serialize_action(action)


@router.get("/actions/{action_id}")
async def get_action_endpoint(
    action_id: str,
    user: CurrentUserDep,
    db: DbSessionDep,
) -> dict[str, Any]:
    action = (
        await db.execute(select(PendingAction).where(PendingAction.id == action_id))
    ).scalar_one_or_none()
    if action is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Action not found")
    if action.actor_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Action belongs to another user",
        )
    return _serialize_action(action)


@router.post("/actions/{action_id}/resolve")
async def resolve_action_endpoint(
    action_id: str,
    body: ActionResolveRequest,
    fastapi_req: FastAPIRequest,
    user_session: CsrfSessionDep,
    db: DbSessionDep,
    clock: ClockDep,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> dict[str, Any]:
    if not idempotency_key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Idempotency-Key header is required",
        )
    actor = user_session.user
    # Release the auth dependency connection before acquiring the transactional command session
    # to prevent connection-pool self-deadlock under high concurrency (T17).
    await db.close()
    return await resolve_pending_action(
        fastapi_req.app.state.session_factory,
        action_id=action_id,
        actor=actor,
        decision=body.decision,
        idempotency_key=idempotency_key,
        clock=clock,
    )


# ---------------------------------------------------------------------------
# 5. Drafts
# ---------------------------------------------------------------------------


@router.post("/drafts", status_code=status.HTTP_201_CREATED)
async def create_draft(
    body: DraftCreateRequest,
    user_session: CsrfSessionDep,
    db: DbSessionDep,
    clock: ClockDep,
) -> dict[str, Any]:
    now = clock.now_utc()
    draft = Draft(
        id=f"DRF-{uuid.uuid4().hex[:12].upper()}",
        user_id=user_session.user.id,
        draft_type=body.draft_type,
        payload_json=body.payload_json,
        status="active",
        version=1,
        created_at=now,
        updated_at=now,
    )
    db.add(draft)
    await db.commit()
    await db.refresh(draft)
    return _serialize_draft(draft)


@router.get("/drafts/{draft_id}")
async def get_draft(
    draft_id: str,
    user: CurrentUserDep,
    db: DbSessionDep,
) -> dict[str, Any]:
    draft = (await db.execute(select(Draft).where(Draft.id == draft_id))).scalar_one_or_none()
    if draft is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Draft not found")
    if draft.user_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Draft belongs to another user",
        )
    return _serialize_draft(draft)


@router.patch("/drafts/{draft_id}")
async def patch_draft(
    draft_id: str,
    body: DraftPatchRequest,
    user_session: CsrfSessionDep,
    db: DbSessionDep,
    clock: ClockDep,
) -> dict[str, Any]:
    draft = (await db.execute(select(Draft).where(Draft.id == draft_id))).scalar_one_or_none()
    if draft is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Draft not found")
    if draft.user_id != user_session.user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Draft belongs to another user",
        )
    if body.expected_version is not None and draft.version != body.expected_version:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Draft version mismatch",
        )
    if body.payload_json is not None:
        draft.payload_json = body.payload_json
    if body.status is not None:
        draft.status = body.status
    draft.version += 1
    draft.updated_at = clock.now_utc()
    await db.commit()
    await db.refresh(draft)
    return _serialize_draft(draft)
