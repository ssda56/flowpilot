from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone, tzinfo
from typing import Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def _load_biz_tz() -> tzinfo:
    try:
        return ZoneInfo("Asia/Shanghai")
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=8), "Asia/Shanghai")


BIZ_TZ: tzinfo = _load_biz_tz()


class Clock(Protocol):
    def now_utc(self) -> datetime: ...

    def now_biz(self) -> datetime: ...

    def today_biz(self) -> date: ...


class SystemClock:
    def now_utc(self) -> datetime:
        return datetime.now(UTC)

    def now_biz(self) -> datetime:
        return self.now_utc().astimezone(BIZ_TZ)

    def today_biz(self) -> date:
        return self.now_biz().date()


class FrozenClock:
    def __init__(self, fixed_time: datetime) -> None:
        if fixed_time.tzinfo is None:
            raise ValueError("FrozenClock requires a timezone-aware datetime")
        self._utc = fixed_time.astimezone(UTC)

    def now_utc(self) -> datetime:
        return self._utc

    def now_biz(self) -> datetime:
        return self._utc.astimezone(BIZ_TZ)

    def today_biz(self) -> date:
        return self.now_biz().date()

    def advance(self, *, seconds: float = 0) -> None:
        from datetime import timedelta

        self._utc = self._utc + timedelta(seconds=seconds)


default_clock: Clock = SystemClock()
