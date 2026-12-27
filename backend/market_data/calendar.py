"""Versioned FX session calendar used to distinguish scheduled closures from gaps."""

from __future__ import annotations

import json
from datetime import UTC, datetime, time, timedelta
from hashlib import sha256
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

Granularity = Literal["M15", "H1"]
NEW_YORK = ZoneInfo("America/New_York")
BAR_DURATION = {"M15": timedelta(minutes=15), "H1": timedelta(hours=1)}
DEFAULT_MARKET_CALENDAR_VERSION = "fx-ny-weekly-oanda-holidays-2024-2025-v2"


class MarketClosureInterval(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    start: AwareDatetime
    end: AwareDatetime

    @field_validator("start", "end")
    @classmethod
    def normalize_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Market closure timestamps must be timezone-aware")
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def validate_interval(self) -> MarketClosureInterval:
        if self.end <= self.start:
            raise ValueError("Market closure end must follow its start")
        return self


class MarketCalendar(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: str = Field(min_length=1, max_length=64)
    closures: tuple[MarketClosureInterval, ...] = Field(default=(), max_length=10000)

    @model_validator(mode="after")
    def validate_closures(self) -> MarketCalendar:
        ordered = sorted(self.closures, key=lambda closure: closure.start)
        if tuple(ordered) != self.closures:
            raise ValueError("Market closure intervals must be sorted")
        if any(
            previous.end > current.start
            for previous, current in zip(self.closures, self.closures[1:], strict=False)
        ):
            raise ValueError("Market closure intervals must not overlap")
        return self

    @property
    def definition_hash(self) -> str:
        payload = json.dumps(
            self.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        return sha256(payload).hexdigest()

    def is_open_bar(self, bar_start: datetime, granularity: Granularity) -> bool:
        start = _utc(bar_start)
        end = start + BAR_DURATION[granularity]
        local = start.astimezone(NEW_YORK)
        local_time = local.timetz().replace(tzinfo=None)
        weekday = local.weekday()
        if weekday == 5 or (weekday == 6 and local_time < time(17)):
            return False
        if weekday == 4 and local_time >= time(17):
            return False
        return not any(start < closure.end and end > closure.start for closure in self.closures)

    def is_scheduled_closure_gap(
        self,
        previous_bar_start: datetime,
        current_bar_start: datetime,
        granularity: Granularity,
    ) -> bool:
        """Return true only when every skipped bar interval is calendar-closed."""
        previous = _utc(previous_bar_start)
        current = _utc(current_bar_start)
        duration = BAR_DURATION[granularity]
        if current - previous <= duration:
            return False
        skipped_bar = previous + duration
        saw_closed_bar = False
        while skipped_bar < current:
            if self.is_open_bar(skipped_bar, granularity):
                return False
            saw_closed_bar = True
            skipped_bar += duration
        return saw_closed_bar


OANDA_PRACTICE_HOLIDAY_CLOSURES = (
    MarketClosureInterval(
        start=datetime(2024, 12, 24, 21, 59, tzinfo=UTC),
        end=datetime(2024, 12, 25, 22, 5, tzinfo=UTC),
    ),
    MarketClosureInterval(
        start=datetime(2024, 12, 31, 21, 59, tzinfo=UTC),
        end=datetime(2025, 1, 1, 22, 5, tzinfo=UTC),
    ),
    MarketClosureInterval(
        start=datetime(2025, 12, 24, 21, 59, tzinfo=UTC),
        end=datetime(2025, 12, 25, 22, 5, tzinfo=UTC),
    ),
    MarketClosureInterval(
        start=datetime(2025, 12, 31, 21, 59, tzinfo=UTC),
        end=datetime(2026, 1, 1, 22, 5, tzinfo=UTC),
    ),
)

DEFAULT_MARKET_CALENDAR = MarketCalendar(
    version=DEFAULT_MARKET_CALENDAR_VERSION,
    closures=OANDA_PRACTICE_HOLIDAY_CLOSURES,
)


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Market-calendar timestamps must be timezone-aware")
    return value.astimezone(UTC)
