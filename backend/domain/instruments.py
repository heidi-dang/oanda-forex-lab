"""Broker-independent instrument metadata contract."""

from __future__ import annotations

import re
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class InstrumentSpec(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    name: str
    type: str
    display_name: str = Field(validation_alias="displayName")
    pip_location: int = Field(validation_alias="pipLocation", ge=-10, le=0)
    display_precision: int = Field(validation_alias="displayPrecision", ge=0, le=10)
    trade_units_precision: int = Field(validation_alias="tradeUnitsPrecision", ge=0, le=8)
    minimum_trade_size: Decimal = Field(validation_alias="minimumTradeSize", gt=0)
    margin_rate: Decimal = Field(validation_alias="marginRate", gt=0)
    maximum_order_units: Decimal | None = Field(
        default=None, validation_alias="maximumOrderUnits", gt=0
    )
    maximum_position_size: Decimal | None = Field(
        default=None, validation_alias="maximumPositionSize", gt=0
    )

    @field_validator("maximum_position_size", mode="before")
    @classmethod
    def normalize_unbounded_position_size(cls, value: object) -> object:
        if value is not None and Decimal(str(value)) == 0:
            return None
        return value

    @field_validator("name")
    @classmethod
    def validate_instrument_name(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Z0-9]+_[A-Z0-9]+", value):
            raise ValueError("Unexpected instrument identifier format")
        return value
