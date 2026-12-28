"""Validated OANDA candle and instrument data contracts."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha256
from typing import Literal, Protocol

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.market_data.calendar import (
    DEFAULT_MARKET_CALENDAR,
    DEFAULT_MARKET_CALENDAR_VERSION,
    MarketCalendar,
    MarketClosureInterval,
)

InstrumentName = Literal["EUR_USD", "AUD_USD", "USD_JPY"]
Granularity = Literal["M15", "H1"]
DataSource = Literal["oanda_practice", "synthetic_fixture"]
PriceComponents = Literal["M", "B", "A", "MB", "MA", "BA", "MBA"]


class CandlePrice(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    open: Decimal = Field(alias="o", gt=0)
    high: Decimal = Field(alias="h", gt=0)
    low: Decimal = Field(alias="l", gt=0)
    close: Decimal = Field(alias="c", gt=0)

    @field_validator("open", "high", "low", "close")
    @classmethod
    def canonical_price(cls, value: Decimal) -> Decimal:
        # Fixed-point representation independent of database trailing zero padding.
        if not value.is_finite():
            raise ValueError("Candle prices must be finite")
        canonical = format(value, "f")
        if "." in canonical:
            canonical = canonical.rstrip("0").rstrip(".")
        return Decimal(canonical)

    @model_validator(mode="after")
    def validate_ohlc_range(self) -> CandlePrice:
        if not all(value.is_finite() for value in (self.open, self.high, self.low, self.close)):
            raise ValueError("Candle prices must be finite")
        if self.high < max(self.open, self.close) or self.low > min(self.open, self.close):
            raise ValueError("Candle high/low does not contain its open and close")
        if self.high < self.low:
            raise ValueError("Candle high must not be below its low")
        return self


class Candle(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    time: AwareDatetime
    bid: CandlePrice | None = None
    ask: CandlePrice | None = None
    mid: CandlePrice | None = None
    volume: int = Field(ge=0)
    complete: bool

    @field_validator("time")
    @classmethod
    def normalize_time_to_utc(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def require_a_price_component(self) -> Candle:
        if self.bid is None and self.ask is None and self.mid is None:
            raise ValueError("Candle has no price components")
        # Bid/ask extrema can occur at different times; compare synchronized
        # opens and closes only, rather than independently aggregated highs/lows.
        if (
            self.bid is not None
            and self.ask is not None
            and (self.bid.open > self.ask.open or self.bid.close > self.ask.close)
        ):
            raise ValueError("Candle has crossed bid/ask quotes")
        return self


class CandleHistory(Protocol):
    """Validated, as-of history fields available to a strategy."""

    @property
    def instrument(self) -> InstrumentName: ...

    @property
    def granularity(self) -> Granularity: ...

    @property
    def candles(self) -> tuple[Candle, ...]: ...

    @property
    def market_calendar(self) -> MarketCalendar: ...


@dataclass(frozen=True, slots=True)
class CandleHistoryView:
    """Lightweight view over a validated, closed-bar history window.

    This view intentionally omits dataset identity and other full-manifest
    fields. It is built only from CandleBatch candles already validated by the
    ingestion/backtest boundary, avoiding a full Pydantic validation and hash
    calculation for every simulated decision bar.
    """

    instrument: InstrumentName
    granularity: Granularity
    candles: tuple[Candle, ...]
    market_calendar: MarketCalendar


class CandleBatch(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    instrument: InstrumentName
    granularity: Granularity
    source: DataSource
    price_components: PriceComponents
    alignment_timezone: Literal["UTC"] = "UTC"
    calendar_version: str = Field(
        default=DEFAULT_MARKET_CALENDAR_VERSION,
        min_length=1,
        max_length=64,
    )
    calendar_closures: tuple[MarketClosureInterval, ...] = Field(default=(), max_length=10000)
    candles: tuple[Candle, ...]
    dataset_hash: str = Field(pattern=r"^[a-f0-9]{64}$")

    @model_validator(mode="after")
    def validate_dataset_integrity(self) -> CandleBatch:
        if not self.candles:
            raise ValueError("Candle batches must contain at least one observation")
        actual_components = _common_price_components(self.candles)
        if actual_components != self.price_components:
            raise ValueError("price_components must match every candle in the batch")
        duration_seconds = {"M15": 15 * 60, "H1": 60 * 60}[self.granularity]
        if any(
            candle.time.second != 0
            or candle.time.microsecond != 0
            or int(candle.time.timestamp()) % duration_seconds
            for candle in self.candles
        ):
            raise ValueError("Candle times must align to their declared UTC granularity")
        MarketCalendar(version=self.calendar_version, closures=self.calendar_closures)
        payload = {
            "instrument": self.instrument,
            "granularity": self.granularity,
            "source": self.source,
            "priceComponents": self.price_components,
            "alignmentTimezone": self.alignment_timezone,
            "calendar": {
                "version": self.calendar_version,
                "closures": [item.model_dump(mode="json") for item in self.calendar_closures],
            },
            "candles": [candle.model_dump(mode="json") for candle in self.candles],
        }
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        if sha256(encoded).hexdigest() != self.dataset_hash:
            raise ValueError("Candle batch dataset_hash does not match its canonical contents")
        return self

    @classmethod
    def build(
        cls,
        *,
        instrument: InstrumentName,
        granularity: Granularity,
        source: DataSource,
        candles: tuple[Candle, ...],
        calendar: MarketCalendar = DEFAULT_MARKET_CALENDAR,
    ) -> CandleBatch:
        if not candles:
            raise ValueError("Candle batches must contain at least one observation")
        price_components = _common_price_components(candles)
        payload = {
            "instrument": instrument,
            "granularity": granularity,
            "source": source,
            "priceComponents": price_components,
            "alignmentTimezone": "UTC",
            "calendar": {
                "version": calendar.version,
                "closures": [item.model_dump(mode="json") for item in calendar.closures],
            },
            "candles": [candle.model_dump(mode="json") for candle in candles],
        }
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return cls(
            instrument=instrument,
            granularity=granularity,
            source=source,
            price_components=price_components,
            calendar_version=calendar.version,
            calendar_closures=calendar.closures,
            candles=candles,
            dataset_hash=sha256(encoded).hexdigest(),
        )

    @property
    def market_calendar(self) -> MarketCalendar:
        return MarketCalendar(version=self.calendar_version, closures=self.calendar_closures)


def _common_price_components(candles: tuple[Candle, ...]) -> PriceComponents:
    availability = tuple(
        "".join(
            component
            for component, value in (
                ("M", candle.mid),
                ("B", candle.bid),
                ("A", candle.ask),
            )
            if value is not None
        )
        for candle in candles
    )
    if not availability or len(set(availability)) != 1:
        raise ValueError("All candles in a batch must have the same price components")
    return availability[0]  # type: ignore[return-value]
