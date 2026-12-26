from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.engine import Dialect
from sqlalchemy.types import DateTime, TypeDecorator


class UTCDateTime(TypeDecorator[datetime]):
    """Stores timezone-aware datetimes as UTC in MySQL DATETIME(6).

    - On bind: rejects naive datetimes, converts aware datetimes to UTC, and strips tzinfo
      for MySQL DATETIME(6) storage.
    - On read: re-attaches timezone.utc so callers always receive UTC-aware datetimes.
    """

    impl = DateTime
    cache_ok = True

    def load_dialect_impl(self, dialect: Dialect) -> Any:
        if dialect.name == "mysql":
            return dialect.type_descriptor(DATETIME(fsp=6))
        return dialect.type_descriptor(DateTime(timezone=True))

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("UTCDateTime requires a timezone-aware datetime")
        utc_dt = value.astimezone(UTC)
        if dialect.name == "mysql":
            return utc_dt.replace(tzinfo=None)
        return utc_dt

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)
