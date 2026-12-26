from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from backend.app.infrastructure.clock import BIZ_TZ

TWO_PLACES = Decimal("0.01")
WORK_WINDOWS: tuple[tuple[time, time], ...] = (
    (time(9, 0), time(12, 0)),
    (time(13, 0), time(18, 0)),
)
MIN_MEETING_MINUTES = 15
MAX_MEETING_MINUTES = 180
STEP_MINUTES = 15


class DomainValidationError(ValueError):
    """Base error for deterministic domain validation failures."""


class InvalidDateRangeError(DomainValidationError):
    """Raised when a date range is inverted, cross-year, or otherwise invalid."""


class CalendarDataMissingError(DomainValidationError):
    """Raised when work_calendar lacks entries for a required date range."""

    def __init__(self, missing_dates: Sequence[date]) -> None:
        self.missing_dates = tuple(sorted(missing_dates))
        preview = ", ".join(d.isoformat() for d in self.missing_dates[:5])
        super().__init__(f"Work calendar data missing for dates: {preview}")


class InvalidCostError(DomainValidationError):
    """Raised when a monetary amount or budget limit violates numeric contracts."""


@dataclass(frozen=True)
class WorkdayCountResult:
    start_date: date
    end_date: date
    calendar_days: int
    workdays: int
    non_workdays: int
    workday_dates: tuple[date, ...]


@dataclass(frozen=True)
class TimeSlot:
    start_at: datetime
    end_at: datetime


@dataclass(frozen=True)
class CostItem:
    name: str
    amount: Decimal | str | int | float


@dataclass(frozen=True)
class CostSummary:
    items_total: Decimal
    hotel_total: Decimal
    allowance_total: Decimal
    grand_total: Decimal
    currency: str = "CNY"


@dataclass(frozen=True)
class ArrivalCheckResult:
    is_late_risk: bool
    is_hard_late: bool
    slack_minutes: int
    earliest_arrival_at_venue: datetime
    buffer_minutes: int


def to_money(value: Decimal | str | float, *, field: str = "amount") -> Decimal:
    try:
        dec = Decimal(str(value)).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError) as exc:
        raise InvalidCostError(f"Invalid monetary value for {field}: {value!r}") from exc
    if dec < Decimal("0.00"):
        raise InvalidCostError(f"{field} must be non-negative, got {dec}")
    return dec


def count_workdays(
    start_date: date,
    end_date: date,
    calendar_map: Mapping[date, bool],
    *,
    allow_cross_year: bool = False,
) -> WorkdayCountResult:
    """Count workdays in inclusive [start_date, end_date] using work_calendar."""
    if start_date > end_date:
        raise InvalidDateRangeError("start_date must be on or before end_date")
    if not allow_cross_year and start_date.year != end_date.year:
        raise InvalidDateRangeError("Cross-year requests are not supported")

    missing: list[date] = []
    workday_dates: list[date] = []
    cur = start_date
    total_days = 0
    while cur <= end_date:
        total_days += 1
        if cur not in calendar_map:
            missing.append(cur)
        elif calendar_map[cur]:
            workday_dates.append(cur)
        cur += timedelta(days=1)

    if missing:
        raise CalendarDataMissingError(missing)

    return WorkdayCountResult(
        start_date=start_date,
        end_date=end_date,
        calendar_days=total_days,
        workdays=len(workday_dates),
        non_workdays=total_days - len(workday_dates),
        workday_dates=tuple(workday_dates),
    )


def validate_meeting_slot(
    start_at: datetime,
    end_at: datetime,
    calendar_map: Mapping[date, bool],
) -> tuple[bool, str | None]:
    """Validate meeting interval against working hours, step, duration, and workday calendar."""
    if start_at.tzinfo is None or end_at.tzinfo is None:
        return False, "Meeting timestamps must be timezone-aware"
    if start_at >= end_at:
        return False, "Meeting start_at must be strictly before end_at"

    start_biz = start_at.astimezone(BIZ_TZ)
    end_biz = end_at.astimezone(BIZ_TZ)

    if start_biz.date() != end_biz.date():
        return False, "Meeting must start and end on the same business date"

    biz_date = start_biz.date()
    if biz_date not in calendar_map:
        return False, f"Work calendar data missing for {biz_date.isoformat()}"
    if not calendar_map[biz_date]:
        return False, f"{biz_date.isoformat()} is not a workday"

    if (
        start_biz.second != 0
        or start_biz.microsecond != 0
        or end_biz.second != 0
        or end_biz.microsecond != 0
        or start_biz.minute % STEP_MINUTES != 0
        or end_biz.minute % STEP_MINUTES != 0
    ):
        return False, "Meeting start/end times must align to 15-minute increments"

    duration_minutes = int((end_at - start_at).total_seconds() // 60)
    if duration_minutes < MIN_MEETING_MINUTES or duration_minutes > MAX_MEETING_MINUTES:
        return False, "Meeting duration must be between 15 and 180 minutes"

    s_time = start_biz.time()
    e_time = end_biz.time()
    for win_start, win_end in WORK_WINDOWS:
        if s_time >= win_start and e_time <= win_end:
            return True, None

    return False, "Meeting must fall within 09:00-12:00 or 13:00-18:00 (excluding lunch)"


def _overlaps(
    start_a: datetime,
    end_a: datetime,
    start_b: datetime,
    end_b: datetime,
) -> bool:
    return start_a < end_b and end_a > start_b


def find_common_slots(
    busy_intervals: Sequence[tuple[datetime, datetime]],
    search_start_date: date,
    search_end_date: date,
    duration_minutes: int,
    calendar_map: Mapping[date, bool],
    *,
    min_start_utc: datetime | None = None,
    max_results: int = 3,
) -> list[TimeSlot]:
    """Find up to `max_results` common free meeting slots in [09:00,12:00) & [13:00,18:00)."""
    if search_start_date > search_end_date:
        raise InvalidDateRangeError("search_start_date must be on or before search_end_date")
    if (
        duration_minutes < MIN_MEETING_MINUTES
        or duration_minutes > MAX_MEETING_MINUTES
        or duration_minutes % STEP_MINUTES != 0
    ):
        raise DomainValidationError(
            "duration_minutes must be between 15 and 180 in 15-minute increments"
        )
    if max_results < 1:
        return []

    normalized_busy: list[tuple[datetime, datetime]] = []
    for b_start, b_end in busy_intervals:
        if b_start.tzinfo is None or b_end.tzinfo is None:
            raise DomainValidationError("Busy intervals must be timezone-aware")
        if b_start < b_end:
            normalized_busy.append((b_start.astimezone(UTC), b_end.astimezone(UTC)))

    min_start = min_start_utc.astimezone(UTC) if min_start_utc is not None else None
    duration = timedelta(minutes=duration_minutes)
    step = timedelta(minutes=STEP_MINUTES)

    results: list[TimeSlot] = []
    cur_date = search_start_date
    while cur_date <= search_end_date and len(results) < max_results:
        if calendar_map.get(cur_date, False):
            for win_start, win_end in WORK_WINDOWS:
                cand_start_biz = datetime.combine(cur_date, win_start, tzinfo=BIZ_TZ)
                win_end_biz = datetime.combine(cur_date, win_end, tzinfo=BIZ_TZ)
                while cand_start_biz + duration <= win_end_biz and len(results) < max_results:
                    cand_start_utc = cand_start_biz.astimezone(UTC)
                    cand_end_utc = (cand_start_biz + duration).astimezone(UTC)
                    if min_start is not None and cand_start_utc < min_start:
                        cand_start_biz += step
                        continue
                    if not any(
                        _overlaps(cand_start_utc, cand_end_utc, b_s, b_e)
                        for b_s, b_e in normalized_busy
                    ):
                        results.append(TimeSlot(start_at=cand_start_utc, end_at=cand_end_utc))
                        # Jump past this slot so suggested alternatives are non-overlapping
                        cand_start_biz += duration
                    else:
                        cand_start_biz += step
        cur_date += timedelta(days=1)

    return results


def sum_costs(
    items: Sequence[CostItem | Decimal | str | int | float] = (),
    *,
    hotel_nights: int = 0,
    hotel_unit_price: Decimal | str | float = Decimal("0.00"),
    daily_allowance: Decimal | str | float = Decimal("0.00"),
    trip_days: int = 0,
    budget_limit: Decimal | str | float | None = None,
) -> CostSummary:
    """Deterministically compute CNY trip costs using Decimal(12,2)."""
    if hotel_nights < 0:
        raise InvalidCostError("hotel_nights must be non-negative")
    if trip_days < 0:
        raise InvalidCostError("trip_days must be non-negative")

    if budget_limit is not None:
        limit_dec = to_money(budget_limit, field="budget_limit")
        if limit_dec <= Decimal("0.00"):
            raise InvalidCostError("budget_limit must be strictly positive")

    items_total = Decimal("0.00")
    for idx, item in enumerate(items):
        if isinstance(item, CostItem):
            items_total += to_money(item.amount, field=item.name)
        else:
            items_total += to_money(item, field=f"items[{idx}]")

    hotel_price_dec = to_money(hotel_unit_price, field="hotel_unit_price")
    allowance_dec = to_money(daily_allowance, field="daily_allowance")

    hotel_total = (hotel_price_dec * Decimal(hotel_nights)).quantize(
        TWO_PLACES, rounding=ROUND_HALF_UP
    )
    allowance_total = (allowance_dec * Decimal(trip_days)).quantize(
        TWO_PLACES, rounding=ROUND_HALF_UP
    )
    grand_total = (items_total + hotel_total + allowance_total).quantize(
        TWO_PLACES, rounding=ROUND_HALF_UP
    )

    return CostSummary(
        items_total=items_total,
        hotel_total=hotel_total,
        allowance_total=allowance_total,
        grand_total=grand_total,
        currency="CNY",
    )


def check_arrival(
    arrival_at: datetime,
    meeting_start_at: datetime,
    *,
    commute_minutes: int = 0,
    buffer_minutes: int = 30,
) -> ArrivalCheckResult:
    """Check whether arrival + commute meets a destination meeting with required buffer."""
    if arrival_at.tzinfo is None or meeting_start_at.tzinfo is None:
        raise DomainValidationError("arrival_at and meeting_start_at must be timezone-aware")
    if commute_minutes < 0 or buffer_minutes < 0:
        raise DomainValidationError("commute_minutes and buffer_minutes must be non-negative")

    arrival_utc = arrival_at.astimezone(UTC)
    meeting_utc = meeting_start_at.astimezone(UTC)
    earliest_venue = arrival_utc + timedelta(minutes=commute_minutes)
    slack_minutes = int((meeting_utc - earliest_venue).total_seconds() // 60)

    return ArrivalCheckResult(
        is_late_risk=slack_minutes < buffer_minutes,
        is_hard_late=slack_minutes < 0,
        slack_minutes=slack_minutes,
        earliest_arrival_at_venue=earliest_venue,
        buffer_minutes=buffer_minutes,
    )
