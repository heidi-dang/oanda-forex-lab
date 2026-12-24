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
    pip_location: int = Field(validation_alias="pipLocation")
    display_precision: int = Field(validation_alias="displayPrecision")
    trade_units_precision: int = Field(validation_alias="tradeUnitsPrecision")
    minimum_trade_size: Decimal = Field(validation_alias="minimumTradeSize", gt=0)
    margin_rate: Decimal = Field(validation_alias="marginRate", ge=0)
    maximum_order_units: Decimal | None = Field(default=None, validation_alias="maximumOrderUnits")
    maximum_position_size: Decimal | None = Field(
        default=None, validation_alias="maximumPositionSize"
    )

    @field_validator("name")
    @classmethod
    def validate_instrument_name(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Z0-9]+_[A-Z0-9]+", value):
            raise ValueError("Unexpected instrument identifier format")
        return value
