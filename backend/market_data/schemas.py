"""Validated OANDA candle and instrument data contracts."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha256
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

InstrumentName = Literal["EUR_USD", "AUD_USD", "USD_JPY"]
Granularity = Literal["M15", "H1"]
DataSource = Literal["oanda_practice", "synthetic_fixture"]


class CandlePrice(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    open: Decimal = Field(alias="o", gt=0)
    high: Decimal = Field(alias="h", gt=0)
    low: Decimal = Field(alias="l", gt=0)
    close: Decimal = Field(alias="c", gt=0)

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


class CandleBatch(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    instrument: InstrumentName
    granularity: Granularity
    source: DataSource
    price_components: Literal["MBA"] = "MBA"
    alignment_timezone: Literal["UTC"] = "UTC"
    candles: tuple[Candle, ...]
    dataset_hash: str = Field(pattern=r"^[a-f0-9]{64}$")

    @model_validator(mode="after")
    def validate_dataset_integrity(self) -> CandleBatch:
        payload = {
            "instrument": self.instrument,
            "granularity": self.granularity,
            "source": self.source,
            "priceComponents": self.price_components,
            "alignmentTimezone": self.alignment_timezone,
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
    ) -> CandleBatch:
        payload = {
            "instrument": instrument,
            "granularity": granularity,
            "source": source,
            "priceComponents": "MBA",
            "alignmentTimezone": "UTC",
            "candles": [candle.model_dump(mode="json") for candle in candles],
        }
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return cls(
            instrument=instrument,
            granularity=granularity,
            source=source,
            candles=candles,
            dataset_hash=sha256(encoded).hexdigest(),
        )
