from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from backend.app.domain.calculations import (
    CalendarDataMissingError,
    CostItem,
    DomainValidationError,
    InvalidCostError,
    InvalidDateRangeError,
    check_arrival,
    count_workdays,
    find_common_slots,
    sum_costs,
)
from backend.app.domain.conflicts import (
    ConflictService,
    ExistingMeetingSpan,
    ExistingRequestSpan,
)
from backend.app.infrastructure.clock import BIZ_TZ
from backend.app.services.blocking import pick_highest_priority_block


def _make_feb_mar_2027_calendar() -> dict[date, bool]:
    cal: dict[date, bool] = {}
    cur = date(2027, 2, 1)
    holidays = {date(2027, 2, d) for d in range(5, 12)}
    adjusted = {date(2027, 2, 14), date(2027, 2, 20)}
    while cur <= date(2027, 3, 31):
        if cur in holidays:
            cal[cur] = False
        elif cur in adjusted:
            cal[cur] = True
        else:
            cal[cur] = cur.weekday() < 5
        cur += timedelta(days=1)
    return cal


def test_count_workdays_holidays_adjusted_cross_month_and_errors() -> None:
    cal = _make_feb_mar_2027_calendar()

    # Feb 4 (Thu, work) + Feb 5-11 (Spring Festival holiday) + Feb 12 (Fri, work)
    # + Feb 13 (Sat, off) + Feb 14 (Sun, adjusted workday) = 3 workdays
    res = count_workdays(date(2027, 2, 4), date(2027, 2, 14), cal)
    assert res.calendar_days == 11
    assert res.workdays == 3
    assert res.workday_dates == (date(2027, 2, 4), date(2027, 2, 12), date(2027, 2, 14))

    # Cross-month within same year: Feb 26 (Fri) -> Mar 2 (Tue) = 3 workdays (Feb 26, Mar 1, Mar 2)
    cross_month = count_workdays(date(2027, 2, 26), date(2027, 3, 2), cal)
    assert cross_month.workdays == 3

    # Cross-year rejected
    with pytest.raises(InvalidDateRangeError, match="Cross-year"):
        count_workdays(date(2027, 12, 30), date(2028, 1, 2), cal)

    # Inverted dates rejected
    with pytest.raises(InvalidDateRangeError):
        count_workdays(date(2027, 3, 5), date(2027, 3, 1), cal)

    # Missing calendar data raises CalendarDataMissingError
    with pytest.raises(CalendarDataMissingError) as exc_info:
        count_workdays(date(2027, 3, 30), date(2027, 4, 2), cal)
    assert date(2027, 4, 1) in exc_info.value.missing_dates


def test_find_common_slots_windows_lunch_step_and_max_three() -> None:
    cal = _make_feb_mar_2027_calendar()
    day = date(2027, 3, 1)  # Monday

    # Busy: 09:00-11:00 and 13:00-14:30 Asia/Shanghai
    busy = [
        (
            datetime(2027, 3, 1, 9, 0, tzinfo=BIZ_TZ).astimezone(UTC),
            datetime(2027, 3, 1, 11, 0, tzinfo=BIZ_TZ).astimezone(UTC),
        ),
        (
            datetime(2027, 3, 1, 13, 0, tzinfo=BIZ_TZ).astimezone(UTC),
            datetime(2027, 3, 1, 14, 30, tzinfo=BIZ_TZ).astimezone(UTC),
        ),
    ]

    slots = find_common_slots(busy, day, day, duration_minutes=60, calendar_map=cal, max_results=3)
    assert len(slots) == 3
    biz_slots = [
        (s.start_at.astimezone(BIZ_TZ).strftime("%H:%M"), s.end_at.astimezone(BIZ_TZ).strftime("%H:%M"))
        for s in slots
    ]
    # Lunch [12:00, 13:00) is excluded
    assert biz_slots == [("11:00", "12:00"), ("14:30", "15:30"), ("15:30", "16:30")]

    # Invalid step / duration rejected
    with pytest.raises(DomainValidationError):
        find_common_slots([], day, day, duration_minutes=20, calendar_map=cal)
    with pytest.raises(DomainValidationError):
        find_common_slots([], day, day, duration_minutes=195, calendar_map=cal)


def test_sum_costs_and_check_arrival() -> None:
    summary = sum_costs(
        [CostItem("高铁往返", "1106.5"), CostItem("市内交通", Decimal("88.255"))],
        hotel_nights=2,
        hotel_unit_price="580",
        daily_allowance="180.00",
        trip_days=3,
        budget_limit="4000.00",
    )
    assert summary.items_total == Decimal("1194.76")
    assert summary.hotel_total == Decimal("1160.00")
    assert summary.allowance_total == Decimal("540.00")
    assert summary.grand_total == Decimal("2894.76")

    with pytest.raises(InvalidCostError):
        sum_costs([CostItem("负数", "-1.00")])
    with pytest.raises(InvalidCostError):
        sum_costs([], budget_limit="0.00")

    # Arrival check: 10:00 arrival + 40 min commute = 10:40 vs 11:00 meeting -> 20 min slack (<30 -> WARN)
    arr = check_arrival(
        datetime(2027, 3, 1, 10, 0, tzinfo=BIZ_TZ),
        datetime(2027, 3, 1, 11, 0, tzinfo=BIZ_TZ),
        commute_minutes=40,
        buffer_minutes=30,
    )
    assert arr.is_late_risk is True
    assert arr.is_hard_late is False
    assert arr.slack_minutes == 20

    # Hard late: 10:00 + 70 min = 11:10 > 11:00 -> slack -10
    late = check_arrival(
        datetime(2027, 3, 1, 10, 0, tzinfo=BIZ_TZ),
        datetime(2027, 3, 1, 11, 0, tzinfo=BIZ_TZ),
        commute_minutes=70,
        buffer_minutes=30,
    )
    assert late.is_late_risk is True
    assert late.is_hard_late is True
    assert late.slack_minutes == -10


def test_conflict_service_matrix_and_block_precedence() -> None:
    cal = _make_feb_mar_2027_calendar()
    existing_req = ExistingRequestSpan(
        id="REQ-1",
        request_type="trip",
        status="approved",
        start_date=date(2027, 3, 2),
        end_date=date(2027, 3, 3),
        employee_id="E01",
    )
    existing_mtg = ExistingMeetingSpan(
        id="MTG-1",
        title="周会",
        start_at=datetime(2027, 3, 1, 10, 0, tzinfo=BIZ_TZ).astimezone(UTC),
        end_at=datetime(2027, 3, 1, 11, 0, tzinfo=BIZ_TZ).astimezone(UTC),
        participant_ids=("E01", "E02"),
    )

    # Leave overlapping meeting only -> WARN
    warn_report = ConflictService.evaluate_leave(
        start_date=date(2027, 3, 1),
        end_date=date(2027, 3, 1),
        workdays=1,
        remaining_days=5,
        existing_requests=[],
        existing_meetings=[existing_mtg],
    )
    assert warn_report.decision == "WARN"
    assert [i.code for i in warn_report.items] == ["leave_overlap_meeting"]

    # Leave overlapping both meeting (WARN) and trip (BLOCK) -> BLOCK wins!
    block_report = ConflictService.evaluate_leave(
        start_date=date(2027, 3, 1),
        end_date=date(2027, 3, 2),
        workdays=2,
        remaining_days=5,
        existing_requests=[existing_req],
        existing_meetings=[existing_mtg],
    )
    assert block_report.decision == "BLOCK"
    assert {"leave_overlap_trip", "leave_overlap_meeting"} == {i.code for i in block_report.items}

    # Meeting during lunch -> BLOCK; overlapping approved trip -> BLOCK
    mtg_block = ConflictService.evaluate_meeting(
        start_at=datetime(2027, 3, 2, 11, 30, tzinfo=BIZ_TZ),
        end_at=datetime(2027, 3, 2, 12, 30, tzinfo=BIZ_TZ),
        participant_ids=["E01"],
        calendar_map=cal,
        existing_meetings=[],
        existing_requests=[existing_req],
    )
    assert mtg_block.decision == "BLOCK"
    assert {"invalid_meeting_slot", "meeting_overlap_approved_trip"} == {
        i.code for i in mtg_block.items
    }


def test_blocking_reason_priority_order() -> None:
    chosen = pick_highest_priority_block(
        [
            ("approver_self_conflict", "self"),
            ("approver_inactive", "inactive"),
            ("balance_record_missing", "no balance"),
            ("policy_rule_missing", "no rule"),
        ]
    )
    assert chosen == ("policy_rule_missing", "no rule")

    chosen2 = pick_highest_priority_block(
        [
            ("approver_missing", "missing"),
            ("calendar_data_missing", "no cal"),
        ]
    )
    assert chosen2 == ("calendar_data_missing", "no cal")
