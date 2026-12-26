from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Literal

from backend.app.domain.calculations import (
    check_arrival,
    validate_meeting_slot,
)
from backend.app.infrastructure.clock import BIZ_TZ

ConflictLevel = Literal["ALLOW", "WARN", "BLOCK"]


@dataclass(frozen=True)
class ConflictItem:
    code: str
    level: ConflictLevel
    message: str
    resource_type: str | None = None
    resource_id: str | None = None


@dataclass(frozen=True)
class ConflictReport:
    decision: ConflictLevel
    items: tuple[ConflictItem, ...]

    @property
    def is_blocked(self) -> bool:
        return self.decision == "BLOCK"

    def to_dict(self) -> dict[str, object]:
        return {
            "decision": self.decision,
            "items": [
                {
                    "code": item.code,
                    "level": item.level,
                    "message": item.message,
                    "resource_type": item.resource_type,
                    "resource_id": item.resource_id,
                }
                for item in self.items
            ],
        }


@dataclass(frozen=True)
class ExistingRequestSpan:
    id: str
    request_type: Literal["leave", "trip"]
    status: str
    start_date: date
    end_date: date
    employee_id: str


@dataclass(frozen=True)
class ExistingMeetingSpan:
    id: str
    title: str
    start_at: datetime
    end_at: datetime
    participant_ids: tuple[str, ...]


def date_range_to_utc_interval(start_date: date, end_date: date) -> tuple[datetime, datetime]:
    """Convert inclusive Asia/Shanghai date range to half-open UTC [start, end)."""
    start_biz = datetime.combine(start_date, time(0, 0), tzinfo=BIZ_TZ)
    end_biz = datetime.combine(end_date + timedelta(days=1), time(0, 0), tzinfo=BIZ_TZ)
    return start_biz.astimezone(UTC), end_biz.astimezone(UTC)


def _dates_overlap(s1: date, e1: date, s2: date, e2: date) -> bool:
    return s1 <= e2 and s2 <= e1


def _times_overlap(s1: datetime, e1: datetime, s2: datetime, e2: datetime) -> bool:
    return s1 < e2 and s2 < e1


def aggregate_conflicts(items: Sequence[ConflictItem]) -> ConflictReport:
    """Aggregate conflicts with strict precedence: BLOCK > WARN > ALLOW."""
    if any(i.level == "BLOCK" for i in items):
        decision: ConflictLevel = "BLOCK"
    elif any(i.level == "WARN" for i in items):
        decision = "WARN"
    else:
        decision = "ALLOW"
    return ConflictReport(decision=decision, items=tuple(items))


class ConflictService:
    """Unified conflict adjudication engine (§2.6), shared by previews and write transactions."""

    ACTIVE_REQUEST_STATUSES = frozenset({"pending_manager", "pending_hr", "approved"})
    PENDING_REQUEST_STATUSES = frozenset({"pending_manager", "pending_hr"})

    @classmethod
    def evaluate_leave(
        cls,
        *,
        start_date: date,
        end_date: date,
        workdays: int,
        remaining_days: int | None,
        existing_requests: Sequence[ExistingRequestSpan],
        existing_meetings: Sequence[ExistingMeetingSpan],
        max_consecutive_workdays_warn: int = 5,
        exclude_request_id: str | None = None,
    ) -> ConflictReport:
        items: list[ConflictItem] = []

        if start_date > end_date:
            items.append(
                ConflictItem(
                    code="invalid_leave_range",
                    level="BLOCK",
                    message="请假开始日期不能晚于结束日期",
                )
            )
        elif start_date.year != end_date.year:
            items.append(
                ConflictItem(
                    code="cross_year_leave_unsupported",
                    level="BLOCK",
                    message="不支持跨自然年请假，请按自然年分别提交",
                )
            )

        if workdays <= 0:
            items.append(
                ConflictItem(
                    code="zero_workdays",
                    level="BLOCK",
                    message="所选日期区间内不包含有效工作日",
                )
            )

        if remaining_days is not None and workdays > remaining_days:
            items.append(
                ConflictItem(
                    code="insufficient_leave_balance",
                    level="BLOCK",
                    message=f"可用年假不足：申请 {workdays} 天，当前可用 {remaining_days} 天",
                )
            )

        if workdays > max_consecutive_workdays_warn:
            items.append(
                ConflictItem(
                    code="long_leave_warning",
                    level="WARN",
                    message=f"单次请假超过 {max_consecutive_workdays_warn} 个工作日，请注意工作交接",
                )
            )

        for req in existing_requests:
            if req.id == exclude_request_id or req.status not in cls.ACTIVE_REQUEST_STATUSES:
                continue
            if _dates_overlap(start_date, end_date, req.start_date, req.end_date):
                code = "leave_overlap_leave" if req.request_type == "leave" else "leave_overlap_trip"
                label = "年假" if req.request_type == "leave" else "差旅"
                items.append(
                    ConflictItem(
                        code=code,
                        level="BLOCK",
                        message=f"与已有{label}申请 {req.id} ({req.start_date}~{req.end_date}) 日期重叠",
                        resource_type="request",
                        resource_id=req.id,
                    )
                )

        if start_date <= end_date:
            leave_start_utc, leave_end_utc = date_range_to_utc_interval(start_date, end_date)
            for mtg in existing_meetings:
                if _times_overlap(leave_start_utc, leave_end_utc, mtg.start_at, mtg.end_at):
                    items.append(
                        ConflictItem(
                            code="leave_overlap_meeting",
                            level="WARN",
                            message=f"请假期间与已排会议《{mtg.title}》({mtg.id}) 存在时间冲突，建议协调改期",
                            resource_type="meeting",
                            resource_id=mtg.id,
                        )
                    )

        return aggregate_conflicts(items)

    @classmethod
    def evaluate_trip(
        cls,
        *,
        start_date: date,
        end_date: date,
        estimated_cost: Decimal,
        hard_budget_cap: Decimal,
        budget_limit: Decimal | None,
        hotel_unit_price: Decimal | None,
        hotel_cap: Decimal | None,
        existing_requests: Sequence[ExistingRequestSpan],
        existing_meetings: Sequence[ExistingMeetingSpan],
        transport_arrival_at: datetime | None = None,
        transport_return_at: datetime | None = None,
        destination_meeting_start_at: datetime | None = None,
        commute_minutes: int = 0,
        arrival_buffer_minutes: int = 30,
        exclude_request_id: str | None = None,
    ) -> ConflictReport:
        items: list[ConflictItem] = []

        if start_date > end_date:
            items.append(
                ConflictItem(
                    code="invalid_trip_range",
                    level="BLOCK",
                    message="差旅开始日期不能晚于结束日期",
                )
            )
        elif start_date.year != end_date.year:
            items.append(
                ConflictItem(
                    code="cross_year_trip_unsupported",
                    level="BLOCK",
                    message="不支持跨自然年差旅申请",
                )
            )

        if (
            transport_arrival_at is not None
            and transport_return_at is not None
            and transport_arrival_at >= transport_return_at
        ):
            items.append(
                ConflictItem(
                    code="invalid_transport_times",
                    level="BLOCK",
                    message="去程到达时间必须早于返程时间",
                )
            )

        effective_cap = (
            min(hard_budget_cap, budget_limit) if budget_limit is not None else hard_budget_cap
        )
        if estimated_cost > effective_cap:
            items.append(
                ConflictItem(
                    code="trip_exceeds_hard_budget",
                    level="BLOCK",
                    message=f"预估总费用 ¥{estimated_cost} 超出预算硬上限 ¥{effective_cap}",
                )
            )

        if (
            hotel_unit_price is not None
            and hotel_cap is not None
            and hotel_unit_price > hotel_cap
        ):
            items.append(
                ConflictItem(
                    code="trip_exceeds_hotel_cap",
                    level="WARN",
                    message=f"住宿单价 ¥{hotel_unit_price}/晚 超过城市标准 ¥{hotel_cap}/晚",
                )
            )

        if transport_arrival_at is not None and destination_meeting_start_at is not None:
            arrival_res = check_arrival(
                transport_arrival_at,
                destination_meeting_start_at,
                commute_minutes=commute_minutes,
                buffer_minutes=arrival_buffer_minutes,
            )
            if arrival_res.is_hard_late:
                items.append(
                    ConflictItem(
                        code="arrival_after_meeting_start",
                        level="BLOCK",
                        message=f"到站并市内通勤后预计迟到 {-arrival_res.slack_minutes} 分钟，无法按时参会",
                    )
                )
            elif arrival_res.is_late_risk:
                items.append(
                    ConflictItem(
                        code="arrival_late_risk",
                        level="WARN",
                        message=(
                            f"到会缓冲仅剩 {arrival_res.slack_minutes} 分钟"
                            f"（制度要求至少 {arrival_buffer_minutes} 分钟），存在迟到风险"
                        ),
                    )
                )

        for req in existing_requests:
            if req.id == exclude_request_id or req.status not in cls.ACTIVE_REQUEST_STATUSES:
                continue
            if _dates_overlap(start_date, end_date, req.start_date, req.end_date):
                code = "trip_overlap_leave" if req.request_type == "leave" else "trip_overlap_trip"
                label = "年假" if req.request_type == "leave" else "差旅"
                items.append(
                    ConflictItem(
                        code=code,
                        level="BLOCK",
                        message=f"与已有{label}申请 {req.id} ({req.start_date}~{req.end_date}) 日期重叠",
                        resource_type="request",
                        resource_id=req.id,
                    )
                )

        if start_date <= end_date:
            trip_start_utc, trip_end_utc = date_range_to_utc_interval(start_date, end_date)
            for mtg in existing_meetings:
                if _times_overlap(trip_start_utc, trip_end_utc, mtg.start_at, mtg.end_at):
                    items.append(
                        ConflictItem(
                            code="trip_overlap_meeting",
                            level="WARN",
                            message=f"差旅期间与已排会议《{mtg.title}》({mtg.id}) 重叠",
                            resource_type="meeting",
                            resource_id=mtg.id,
                        )
                    )

        return aggregate_conflicts(items)

    @classmethod
    def evaluate_meeting(
        cls,
        *,
        start_at: datetime,
        end_at: datetime,
        participant_ids: Sequence[str],
        calendar_map: Mapping[date, bool],
        existing_meetings: Sequence[ExistingMeetingSpan],
        existing_requests: Sequence[ExistingRequestSpan],
        exclude_meeting_id: str | None = None,
    ) -> ConflictReport:
        items: list[ConflictItem] = []

        valid_slot, reason = validate_meeting_slot(start_at, end_at, calendar_map)
        if not valid_slot:
            items.append(
                ConflictItem(
                    code="invalid_meeting_slot",
                    level="BLOCK",
                    message=reason or "会议时段不符合公司排会规范",
                )
            )

        participant_set = set(participant_ids)
        if not participant_set:
            items.append(
                ConflictItem(
                    code="empty_participants",
                    level="BLOCK",
                    message="会议至少需要一名参会人",
                )
            )

        start_utc = start_at.astimezone(UTC) if start_at.tzinfo else start_at
        end_utc = end_at.astimezone(UTC) if end_at.tzinfo else end_at

        for mtg in existing_meetings:
            if mtg.id == exclude_meeting_id:
                continue
            overlapping_users = participant_set.intersection(mtg.participant_ids)
            if overlapping_users and _times_overlap(start_utc, end_utc, mtg.start_at, mtg.end_at):
                items.append(
                    ConflictItem(
                        code="meeting_overlap_meeting",
                        level="BLOCK",
                        message=f"参会人在该时段已有冲突会议 ({len(overlapping_users)} 人冲突)",
                        resource_type="meeting",
                        resource_id=mtg.id,
                    )
                )

        if start_at.tzinfo is not None:
            mtg_biz_date = start_at.astimezone(BIZ_TZ).date()
            for req in existing_requests:
                if req.employee_id not in participant_set:
                    continue
                if req.status not in cls.ACTIVE_REQUEST_STATUSES:
                    continue
                if req.start_date <= mtg_biz_date <= req.end_date:
                    if req.status == "approved":
                        code = (
                            "meeting_overlap_approved_leave"
                            if req.request_type == "leave"
                            else "meeting_overlap_approved_trip"
                        )
                        items.append(
                            ConflictItem(
                                code=code,
                                level="BLOCK",
                                message="参会人在该日期存在已批准的休假或差旅占用",
                                resource_type="request",
                                resource_id=req.id,
                            )
                        )
                    elif req.status in cls.PENDING_REQUEST_STATUSES:
                        items.append(
                            ConflictItem(
                                code="meeting_overlap_pending_request",
                                level="WARN",
                                message="参会人在该日期存在审批中的请假或差旅申请",
                                resource_type="request",
                                resource_id=req.id,
                            )
                        )

        return aggregate_conflicts(items)
