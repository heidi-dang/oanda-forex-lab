"""Sanitized OANDA v20 transaction contracts shared by read and Practice flows."""

from __future__ import annotations

import re
from decimal import Decimal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
)

from backend.market_data.schemas import InstrumentName


class BrokerTradeOpened(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    trade_id: str = Field(validation_alias="tradeID", min_length=1, max_length=64)
    units: Decimal = Field(allow_inf_nan=False)
    price: Decimal | None = Field(default=None, gt=0, allow_inf_nan=False)
    stop_loss_order_id: str | None = Field(
        default=None,
        validation_alias="stopLossOrderID",
        max_length=64,
    )


class BrokerTradeClosed(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    trade_id: str = Field(validation_alias="tradeID", min_length=1, max_length=64)
    units: Decimal = Field(allow_inf_nan=False)


class BrokerTradeReduced(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    trade_id: str = Field(validation_alias="tradeID", min_length=1, max_length=64)
    units: Decimal = Field(allow_inf_nan=False)


class BrokerClientExtensions(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    id: str = Field(min_length=1, max_length=32)


class BrokerTransaction(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    transaction_id: str = Field(validation_alias="id", min_length=1, max_length=64)
    transaction_type: str = Field(validation_alias="type", min_length=1, max_length=48)
    account_id: str | None = Field(default=None, validation_alias="accountID", max_length=64)
    order_id: str | None = Field(default=None, validation_alias="orderID", max_length=64)
    request_id: str | None = Field(default=None, validation_alias="requestID", max_length=64)
    batch_id: str | None = Field(default=None, validation_alias="batchID", max_length=64)
    trade_id: str | None = Field(default=None, validation_alias="tradeID", max_length=64)
    time: AwareDatetime | None = None
    instrument: InstrumentName | None = None
    units: Decimal | None = Field(default=None, allow_inf_nan=False)
    price: Decimal | None = Field(default=None, gt=0, allow_inf_nan=False)
    account_balance: Decimal | None = Field(
        default=None,
        validation_alias="accountBalance",
        allow_inf_nan=False,
    )
    realized_pl: Decimal | None = Field(default=None, validation_alias="pl", allow_inf_nan=False)
    financing: Decimal | None = Field(default=None, allow_inf_nan=False)
    commission: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)
    guaranteed_execution_fee: Decimal | None = Field(
        default=None,
        validation_alias="guaranteedExecutionFee",
        ge=0,
        allow_inf_nan=False,
    )
    half_spread_cost: Decimal | None = Field(
        default=None,
        validation_alias="halfSpreadCost",
        allow_inf_nan=False,
    )
    reject_reason: str | None = Field(default=None, validation_alias="rejectReason", max_length=64)
    client_extensions: BrokerClientExtensions | None = Field(
        default=None,
        validation_alias="clientExtensions",
    )
    trade_opened: BrokerTradeOpened | None = Field(default=None, validation_alias="tradeOpened")
    trades_closed: tuple[BrokerTradeClosed, ...] = Field(
        default=(),
        validation_alias="tradesClosed",
    )
    trade_reduced: BrokerTradeReduced | None = Field(default=None, validation_alias="tradeReduced")

    @field_validator("transaction_id", "order_id", "request_id", "batch_id", "trade_id")
    @classmethod
    def allow_only_broker_identifiers(cls, value: str | None) -> str | None:
        if value is not None and not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value):
            raise ValueError("Unexpected broker identifier format")
        return value

    @field_validator("transaction_id")
    @classmethod
    def require_numeric_transaction_id(cls, value: str) -> str:
        if not re.fullmatch(r"\d{1,64}", value):
            raise ValueError("OANDA transaction identifiers must be numeric")
        return value


class PracticeTransactionsPage(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    transactions: tuple[BrokerTransaction, ...]
    last_transaction_id: str = Field(validation_alias="lastTransactionID", min_length=1)

    @field_validator("last_transaction_id")
    @classmethod
    def validate_last_transaction_id(cls, value: str) -> str:
        if not re.fullmatch(r"\d{1,64}", value):
            raise ValueError("OANDA transaction cursors must be numeric")
        return value
