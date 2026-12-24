"""Shared signal contracts: strategies emit no units and no broker orders."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

from backend.market_data.schemas import InstrumentName

SignalSide = Literal["LONG", "SHORT", "FLAT"]


class PortfolioView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    position_units: Decimal = Decimal("0")
    bars_held: int = Field(default=0, ge=0)
    nav: Decimal = Field(gt=0)


class Signal(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    strategy_id: str = Field(min_length=1, max_length=64)
    strategy_version: str = Field(min_length=1, max_length=32)
    parameter_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    instrument: InstrumentName
    bar_end_utc: AwareDatetime
    side: SignalSide
    reason_codes: tuple[str, ...] = Field(min_length=1)
    data_quality: Literal["valid", "degraded"] = "valid"
    stop_distance: Decimal | None = Field(default=None, gt=0)

    @field_validator("bar_end_utc")
    @classmethod
    def normalize_bar_end_to_utc(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)

    @property
    def is_entry(self) -> bool:
        return self.side in {"LONG", "SHORT"}
