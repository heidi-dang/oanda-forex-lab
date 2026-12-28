"""Conservative simulation risk evaluator with Decimal-only sizing."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import ROUND_DOWN, Decimal
from enum import StrEnum
from hashlib import sha256
from typing import Literal, cast

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.domain.signals import Signal
from backend.market_data.schemas import InstrumentName

ZERO = Decimal("0")
ONE = Decimal("1")
RECONCILIATION_FRESHNESS_SECONDS = 15


class RiskReason(StrEnum):
    PAUSED = "PAUSED"
    MODE_DENIED = "MODE_DENIED"
    STALE_QUOTE = "STALE_QUOTE"
    STALE_SIGNAL = "STALE_SIGNAL"
    STREAM_LOST = "STREAM_LOST"
    UNKNOWN_ORDER = "UNKNOWN_ORDER"
    ACCOUNT_MISMATCH = "ACCOUNT_MISMATCH"
    DATA_GAP = "DATA_GAP"
    NO_STOP = "NO_STOP"
    INVALID_SIZE = "INVALID_SIZE"
    MIN_SIZE = "MIN_SIZE"
    DAILY_LOSS = "DAILY_LOSS"
    DRAWDOWN = "DRAWDOWN"
    EXPOSURE_LIMIT = "EXPOSURE_LIMIT"
    MARGIN_LIMIT = "MARGIN_LIMIT"
    SPREAD_LIMIT = "SPREAD_LIMIT"
    DUPLICATE = "DUPLICATE"
    NO_CONVERSION = "NO_CONVERSION"
    DB_UNAVAILABLE = "DB_UNAVAILABLE"
    CLOCK_SKEW = "CLOCK_SKEW"
    STRATEGY_CONFLICT = "STRATEGY_CONFLICT"
    INSTRUMENT_DENIED = "INSTRUMENT_DENIED"
    MARKET_CLOSED = "MARKET_CLOSED"
    CONSECUTIVE_LOSSES = "CONSECUTIVE_LOSSES"
    RISK_REDUCING_EXIT = "RISK_REDUCING_EXIT"
    STALE_RECONCILIATION = "STALE_RECONCILIATION"
    G1_NOT_PASSED = "G1_NOT_PASSED"
    G2_NOT_PASSED = "G2_NOT_PASSED"


class RiskPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: str = "1.0.0"
    max_trade_risk_fraction: Decimal = Field(
        default=Decimal("0.0025"), gt=ZERO, le=Decimal("0.0025")
    )
    max_aggregate_risk_fraction: Decimal = Field(
        default=Decimal("0.005"), gt=ZERO, le=Decimal("0.005")
    )
    max_daily_loss_fraction: Decimal = Field(default=Decimal("0.01"), gt=ZERO, le=Decimal("0.01"))
    max_drawdown_fraction: Decimal = Field(default=Decimal("0.05"), gt=ZERO, le=Decimal("0.05"))
    max_gross_notional_fraction: Decimal = Field(default=ONE, gt=ZERO, le=ONE)
    max_margin_utilization_fraction: Decimal = Field(
        default=Decimal("0.20"), gt=ZERO, le=Decimal("0.20")
    )
    max_positions: int = Field(default=1, ge=1, le=1)
    max_attempts_per_utc_day: int = Field(default=5, ge=1, le=5)
    max_quote_age_seconds: int = Field(default=10, ge=1, le=10)
    max_signal_age_seconds: int = Field(default=3600, ge=1, le=3600)
    pause_after_consecutive_losses: int = Field(default=3, ge=1, le=3)
    max_spread_by_instrument: tuple[tuple[InstrumentName, Decimal], ...] = ()

    @field_validator("max_spread_by_instrument", mode="before")
    @classmethod
    def normalize_spread_limits(cls, value: object) -> tuple[tuple[InstrumentName, Decimal], ...]:
        if isinstance(value, Mapping):
            raw_pairs: tuple[object, ...] = tuple(value.items())
        elif value is None:
            raw_pairs = ()
        elif isinstance(value, (tuple, list)):
            raw_pairs = tuple(value)
        else:
            raise ValueError("Spread limits must be a mapping or a sequence of pairs")
        if any(not isinstance(pair, (tuple, list)) or len(pair) != 2 for pair in raw_pairs):
            raise ValueError("Each spread limit must contain an instrument and a value")
        pairs = cast(tuple[tuple[InstrumentName, Decimal], ...], raw_pairs)
        return tuple(sorted(pairs))

    @model_validator(mode="after")
    def validate_spread_limits(self) -> RiskPolicy:
        instruments = [instrument for instrument, _ in self.max_spread_by_instrument]
        if len(instruments) != len(set(instruments)):
            raise ValueError("Each instrument can have only one spread limit")
        if any(value <= ZERO for _, value in self.max_spread_by_instrument):
            raise ValueError("Configured spread limits must be positive")
        return self

    @property
    def policy_hash(self) -> str:
        payload = self.model_dump(mode="json")
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        return sha256(encoded).hexdigest()

    def spread_limit(self, instrument: InstrumentName) -> Decimal | None:
        return dict(self.max_spread_by_instrument).get(instrument)


class RiskContext(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    signal: Signal
    execution_mode: Literal["simulation", "practice"] = "simulation"
    local_research_run: bool = False
    practice_submission_authorized: bool = False
    paused: bool = True
    now: AwareDatetime
    quote_time: AwareDatetime | None = None
    nav: Decimal = ZERO
    day_start_nav: Decimal = ZERO
    high_water_nav_adjusted: Decimal = ZERO
    cumulative_external_flows: Decimal = ZERO
    daily_external_flows: Decimal = ZERO
    open_and_reserved_stop_risk: Decimal = ZERO
    gross_notional: Decimal = ZERO
    open_positions: int = 0
    order_attempts_today: int = 0
    consecutive_losses: int = 0
    current_position_units: Decimal = ZERO
    current_position_instrument: InstrumentName | None = None
    price: Decimal = ZERO
    spread: Decimal | None = None
    max_adverse_price_delta: Decimal | None = None
    quote_to_account_rate: Decimal | None = None
    additional_cost_per_unit: Decimal = ZERO
    notional_per_unit_account: Decimal | None = None
    margin_per_unit_account: Decimal | None = None
    current_margin: Decimal = ZERO
    minimum_trade_size: Decimal = ZERO
    trade_units_precision: int = 0
    market_tradeable: bool = False
    stream_healthy: bool = False
    database_available: bool = False
    data_gap: bool = True
    duplicate: bool = False
    instrument_allowed: bool = False
    strategy_conflict: bool = False
    unresolved_order: bool = False
    account_matches: bool = False
    risk_snapshot_id: str | None = Field(default=None, min_length=1, max_length=64)
    risk_scope_hash: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    risk_account_hash: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    risk_snapshot_hash: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    risk_snapshot_payload: str | None = Field(default=None, max_length=200_000)
    risk_context_binding_hash: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    risk_control_state: Literal["paused", "armed", "fault"] | None = None
    strategy_frozen: bool = False
    risk_policy_approved: bool = False
    g1_passed: bool = False
    g2_passed: bool = False
    risk_snapshot_at: AwareDatetime | None = None
    reconciliation_at: AwareDatetime | None = None
    control_generation: int | None = Field(default=None, ge=0)

    @field_validator("now", "quote_time", "risk_snapshot_at", "reconciliation_at")
    @classmethod
    def normalize_times_to_utc(cls, value: datetime | None) -> datetime | None:
        return value.astimezone(UTC) if value is not None else None

    @model_validator(mode="after")
    def validate_nonnegative_counters(self) -> RiskContext:
        if (
            min(
                self.open_positions,
                self.order_attempts_today,
                self.consecutive_losses,
                self.trade_units_precision,
            )
            < 0
        ):
            raise ValueError("Risk counters and precision must not be negative")
        return self


class RiskDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    approved: bool
    action: Literal["OPEN", "REDUCE"] = "OPEN"
    reason_codes: tuple[RiskReason, ...]
    signed_units: Decimal
    estimated_loss_per_unit: Decimal | None
    estimated_total_loss: Decimal
    allowed_loss_budget: Decimal
    policy_hash: str
    risk_snapshot_hash: str | None = None


class RiskEngine:
    def __init__(self, policy: RiskPolicy | None = None) -> None:
        self.policy = policy or RiskPolicy()

    def evaluate(self, context: RiskContext) -> RiskDecision:
        gate_reasons: list[RiskReason] = []
        if context.execution_mode == "practice" and (
            context.local_research_run or not context.practice_submission_authorized
        ):
            gate_reasons.append(RiskReason.MODE_DENIED)
        if context.execution_mode == "practice" and not context.g1_passed:
            gate_reasons.append(RiskReason.G1_NOT_PASSED)
        if context.execution_mode == "practice" and not context.g2_passed:
            gate_reasons.append(RiskReason.G2_NOT_PASSED)
        if gate_reasons:
            return self._blocked(tuple(dict.fromkeys(gate_reasons)))
        if context.execution_mode == "practice" and (
            context.risk_snapshot_hash is None
            or context.risk_snapshot_at is None
            or context.reconciliation_at is None
            or context.control_generation is None
        ):
            return self._blocked((RiskReason.MODE_DENIED,))
        if context.execution_mode == "practice" and (
            context.max_adverse_price_delta is None or context.max_adverse_price_delta <= ZERO
        ):
            return self._blocked((RiskReason.INVALID_SIZE,))
        if context.execution_mode == "practice":
            snapshot_at = context.risk_snapshot_at
            reconciliation_at = context.reconciliation_at
            assert snapshot_at is not None and reconciliation_at is not None
            if context.now < snapshot_at or context.now < reconciliation_at:
                return self._blocked((RiskReason.CLOCK_SKEW,))
            if (context.now - reconciliation_at).total_seconds() > RECONCILIATION_FRESHNESS_SECONDS:
                return self._blocked((RiskReason.STALE_RECONCILIATION,))
            if (context.now - snapshot_at).total_seconds() > RECONCILIATION_FRESHNESS_SECONDS:
                return self._blocked((RiskReason.STALE_RECONCILIATION,))
        if context.signal.side == "FLAT":
            if (
                context.current_position_units == ZERO
                or context.current_position_instrument != context.signal.instrument
            ):
                return self._blocked((RiskReason.STRATEGY_CONFLICT,))
            return RiskDecision(
                approved=True,
                action="REDUCE",
                reason_codes=(RiskReason.RISK_REDUCING_EXIT,),
                signed_units=-context.current_position_units,
                estimated_loss_per_unit=None,
                estimated_total_loss=ZERO,
                allowed_loss_budget=ZERO,
                policy_hash=self.policy.policy_hash,
                risk_snapshot_hash=context.risk_snapshot_hash,
            )
        reasons: list[RiskReason] = []
        if context.paused:
            reasons.append(RiskReason.PAUSED)
        if context.unresolved_order:
            reasons.append(RiskReason.UNKNOWN_ORDER)
        if not context.local_research_run and not context.account_matches:
            reasons.append(RiskReason.ACCOUNT_MISMATCH)
        if not context.instrument_allowed:
            reasons.append(RiskReason.INSTRUMENT_DENIED)
        if not context.local_research_run and not context.database_available:
            reasons.append(RiskReason.DB_UNAVAILABLE)
        if not context.market_tradeable:
            reasons.append(RiskReason.MARKET_CLOSED)
        if not context.local_research_run and not context.stream_healthy:
            reasons.append(RiskReason.STREAM_LOST)
        if context.data_gap:
            reasons.append(RiskReason.DATA_GAP)
        if context.signal.data_quality != "valid":
            reasons.append(RiskReason.DATA_GAP)
        if context.duplicate:
            reasons.append(RiskReason.DUPLICATE)
        if context.strategy_conflict:
            reasons.append(RiskReason.STRATEGY_CONFLICT)
        if context.consecutive_losses >= self.policy.pause_after_consecutive_losses:
            reasons.append(RiskReason.CONSECUTIVE_LOSSES)
        if context.order_attempts_today >= self.policy.max_attempts_per_utc_day:
            reasons.append(RiskReason.EXPOSURE_LIMIT)
        if context.open_positions >= self.policy.max_positions:
            reasons.append(RiskReason.EXPOSURE_LIMIT)
        if context.current_position_units != ZERO:
            reasons.append(RiskReason.STRATEGY_CONFLICT)
        if context.open_and_reserved_stop_risk < ZERO or context.gross_notional < ZERO:
            reasons.append(RiskReason.INVALID_SIZE)
        if context.current_margin < ZERO:
            reasons.append(RiskReason.MARGIN_LIMIT)
        if context.nav <= ZERO or context.price <= ZERO:
            reasons.append(RiskReason.INVALID_SIZE)
        if context.signal.stop_distance is None or context.signal.stop_distance <= ZERO:
            reasons.append(RiskReason.NO_STOP)
        elif context.signal.side == "LONG" and context.signal.stop_distance >= context.price:
            reasons.append(RiskReason.INVALID_SIZE)
        if context.signal.bar_end_utc > context.now:
            reasons.append(RiskReason.CLOCK_SKEW)
        elif (
            context.now - context.signal.bar_end_utc
        ).total_seconds() > self.policy.max_signal_age_seconds:
            reasons.append(RiskReason.STALE_SIGNAL)
        if context.quote_time is None:
            reasons.append(RiskReason.STALE_QUOTE)
        elif context.now < context.quote_time:
            reasons.append(RiskReason.CLOCK_SKEW)
        elif (context.now - context.quote_time).total_seconds() > self.policy.max_quote_age_seconds:
            reasons.append(RiskReason.STALE_QUOTE)
        maximum_spread = self.policy.spread_limit(context.signal.instrument)
        if (
            context.spread is None
            or maximum_spread is None
            or context.spread < ZERO
            or context.spread > maximum_spread
        ):
            reasons.append(RiskReason.SPREAD_LIMIT)
        if context.quote_to_account_rate is None or context.quote_to_account_rate <= ZERO:
            reasons.append(RiskReason.NO_CONVERSION)
        if context.additional_cost_per_unit < ZERO:
            reasons.append(RiskReason.INVALID_SIZE)
        if context.notional_per_unit_account is None or context.notional_per_unit_account <= ZERO:
            reasons.append(RiskReason.EXPOSURE_LIMIT)
        if context.margin_per_unit_account is None or context.margin_per_unit_account <= ZERO:
            reasons.append(RiskReason.MARGIN_LIMIT)
        if context.minimum_trade_size <= ZERO:
            reasons.append(RiskReason.MIN_SIZE)
        if context.trade_units_precision > 8:
            reasons.append(RiskReason.INVALID_SIZE)
        if context.day_start_nav <= ZERO or context.high_water_nav_adjusted <= ZERO:
            reasons.append(RiskReason.INVALID_SIZE)
        if reasons:
            return self._blocked(tuple(dict.fromkeys(reasons)))

        assert context.quote_to_account_rate is not None
        assert context.notional_per_unit_account is not None
        assert context.margin_per_unit_account is not None
        assert context.signal.stop_distance is not None
        loss_per_unit = (
            context.signal.stop_distance * context.quote_to_account_rate
            + context.additional_cost_per_unit
        )
        if loss_per_unit <= ZERO:
            return self._blocked((RiskReason.INVALID_SIZE,))

        daily_adjusted_nav = context.nav - context.daily_external_flows
        daily_loss = max(context.day_start_nav - daily_adjusted_nav, ZERO)
        daily_cap = context.day_start_nav * self.policy.max_daily_loss_fraction
        adjusted_nav = context.nav - context.cumulative_external_flows
        drawdown = max(context.high_water_nav_adjusted - adjusted_nav, ZERO)
        drawdown_cap = context.high_water_nav_adjusted * self.policy.max_drawdown_fraction
        if daily_loss >= daily_cap:
            return self._blocked((RiskReason.DAILY_LOSS,))
        if drawdown >= drawdown_cap:
            return self._blocked((RiskReason.DRAWDOWN,))

        trade_cap = context.nav * self.policy.max_trade_risk_fraction
        aggregate_cap = context.nav * self.policy.max_aggregate_risk_fraction
        remaining_aggregate = aggregate_cap - context.open_and_reserved_stop_risk
        # Reserve risk for existing open/unknown orders before admitting a new
        # position. Counting it only against the aggregate cap can breach the
        # daily or high-water budget after both positions stop out.
        remaining_daily = daily_cap - daily_loss - context.open_and_reserved_stop_risk
        remaining_drawdown = drawdown_cap - drawdown - context.open_and_reserved_stop_risk
        allowed_loss = min(
            trade_cap,
            remaining_aggregate,
            remaining_daily,
            remaining_drawdown,
        )
        if allowed_loss <= ZERO:
            return self._blocked((RiskReason.EXPOSURE_LIMIT,))

        quantum = ONE.scaleb(-context.trade_units_precision)
        units_by_risk = _floor_to_precision(allowed_loss / loss_per_unit, quantum)
        remaining_notional = (
            context.nav * self.policy.max_gross_notional_fraction - context.gross_notional
        )
        units_by_notional = _floor_to_precision(
            max(remaining_notional, ZERO) / context.notional_per_unit_account,
            quantum,
        )
        remaining_margin = (
            context.nav * self.policy.max_margin_utilization_fraction - context.current_margin
        )
        units_by_margin = _floor_to_precision(
            max(remaining_margin, ZERO) / context.margin_per_unit_account,
            quantum,
        )
        units = min(units_by_risk, units_by_notional, units_by_margin)
        if units < context.minimum_trade_size:
            reason = (
                RiskReason.MARGIN_LIMIT
                if units_by_margin < context.minimum_trade_size
                else RiskReason.EXPOSURE_LIMIT
                if units_by_notional < context.minimum_trade_size
                else RiskReason.MIN_SIZE
            )
            return self._blocked((reason,), allowed_loss=allowed_loss)
        estimated_loss = units * loss_per_unit
        if estimated_loss > allowed_loss:
            return self._blocked((RiskReason.INVALID_SIZE,), allowed_loss=allowed_loss)
        signed_units = units if context.signal.side == "LONG" else -units
        return RiskDecision(
            approved=True,
            action="OPEN",
            reason_codes=(),
            signed_units=signed_units,
            estimated_loss_per_unit=loss_per_unit,
            estimated_total_loss=estimated_loss,
            allowed_loss_budget=allowed_loss,
            policy_hash=self.policy.policy_hash,
            risk_snapshot_hash=context.risk_snapshot_hash,
        )

    def _blocked(
        self,
        reasons: tuple[RiskReason, ...],
        *,
        allowed_loss: Decimal = ZERO,
    ) -> RiskDecision:
        return RiskDecision(
            approved=False,
            action="OPEN",
            reason_codes=reasons,
            signed_units=ZERO,
            estimated_loss_per_unit=None,
            estimated_total_loss=ZERO,
            allowed_loss_budget=allowed_loss,
            policy_hash=self.policy.policy_hash,
            risk_snapshot_hash=None,
        )


def _floor_to_precision(value: Decimal, quantum: Decimal) -> Decimal:
    return value.quantize(quantum, rounding=ROUND_DOWN)
