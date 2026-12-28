"""Closed-bar local simulator with next-bar fills and adverse stop gaps."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_CEILING, ROUND_DOWN, ROUND_FLOOR, Decimal
from typing import Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from backend.domain.instruments import InstrumentSpec
from backend.domain.signals import PortfolioView, Signal
from backend.market_data.schemas import Candle, CandleBatch, CandleHistoryView, CandlePrice
from backend.risk.engine import RiskContext, RiskEngine, RiskPolicy
from backend.strategies.baselines import (
    TIMEFRAME_DURATION,
    RegimeFilter,
    RegimeFilterParams,
    Strategy,
    StrategyNoEntry,
)

ZERO = Decimal("0")


class ConversionObservation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    effective_at: AwareDatetime
    published_at: AwareDatetime
    rate: Decimal = Field(gt=ZERO)
    source_id: str = Field(min_length=1, max_length=64)

    @field_validator("effective_at", "published_at")
    @classmethod
    def normalize_observation_time(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def validate_publication_time(self) -> ConversionObservation:
        if self.published_at > self.effective_at:
            raise ValueError("A conversion rate cannot be used before it was published")
        return self


class ScheduledFinancing(BaseModel):
    """A dated per-unit rollover cost in quote currency; negative rates are credits."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    effective_at: AwareDatetime
    published_at: AwareDatetime
    long_cost_per_unit_quote: Decimal
    short_cost_per_unit_quote: Decimal
    multiplier: Decimal = Field(default=Decimal("1"), ge=ZERO, le=Decimal("10"))
    source_id: str = Field(min_length=1, max_length=64)

    @field_validator("effective_at", "published_at")
    @classmethod
    def normalize_financing_time(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def validate_financing_values(self) -> ScheduledFinancing:
        if self.published_at > self.effective_at:
            raise ValueError("Financing schedule cannot be used before publication")
        if (
            not self.long_cost_per_unit_quote.is_finite()
            or not self.short_cost_per_unit_quote.is_finite()
        ):
            raise ValueError("Financing schedule amounts must be finite")
        return self


class SimulationCosts(BaseModel):
    """All cost terms are explicit, including test-only zero assumptions."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    account_currency: str = Field(min_length=3, max_length=3)
    quote_to_account_rate: Decimal | None = Field(default=None, gt=ZERO)
    conversion_observations: tuple[ConversionObservation, ...] = ()
    maximum_conversion_age_seconds: int = Field(default=259200, ge=1, le=604800)
    commission_per_unit: Decimal = Field(ge=ZERO)
    slippage_price: Decimal = Field(ge=ZERO)
    financing_per_unit_per_bar: Decimal = Field(ge=ZERO)
    financing_schedule: tuple[ScheduledFinancing, ...] = ()
    conversion_stress_factor: Decimal = Field(default=Decimal("1"), ge=1, le=Decimal("2"))
    assumption_label: str = Field(min_length=8, max_length=240)

    @model_validator(mode="after")
    def validate_dated_assumptions(self) -> SimulationCosts:
        observation_times = [item.effective_at for item in self.conversion_observations]
        if observation_times != sorted(set(observation_times)):
            raise ValueError("Conversion observations must be strictly time-ordered")
        financing_times = [item.effective_at for item in self.financing_schedule]
        if financing_times != sorted(set(financing_times)):
            raise ValueError("Financing events must be strictly time-ordered")
        if self.financing_schedule and self.financing_per_unit_per_bar != ZERO:
            raise ValueError("Use either a dated financing schedule or a per-bar proxy, not both")
        return self


class SimulatedFinancingEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    time: AwareDatetime
    signed_units: Decimal
    account_amount: Decimal
    per_unit_cost_quote: Decimal | None
    per_unit_cost_account: Decimal | None
    multiplier: Decimal
    conversion_rate: Decimal | None
    source_id: str

    @field_validator("time")
    @classmethod
    def normalize_financing_event_time(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)


def conversion_rate_at(costs: SimulationCosts, at: datetime) -> Decimal:
    """Return a published, fresh conversion observation without future lookup."""
    if at.tzinfo is None or at.utcoffset() is None:
        raise ValueError("Conversion lookup time must be timezone-aware")
    instant = at.astimezone(UTC)
    if costs.conversion_observations:
        eligible = [
            item
            for item in costs.conversion_observations
            if item.effective_at <= instant and item.published_at <= instant
        ]
        if not eligible:
            raise ValueError("No published quote-to-account conversion exists at this time")
        observation = eligible[-1]
        age = (instant - observation.effective_at).total_seconds()
        if age > costs.maximum_conversion_age_seconds:
            raise ValueError("Quote-to-account conversion observation is stale")
        return observation.rate
    if costs.quote_to_account_rate is None:
        raise ValueError("Quote-to-account conversion is required for simulation")
    return costs.quote_to_account_rate


def _conversion_for_pnl(costs: SimulationCosts, rate: Decimal, quote_amount: Decimal) -> Decimal:
    if quote_amount < ZERO:
        return rate * costs.conversion_stress_factor
    return rate


class SimulationConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    starting_balance: Decimal = Field(gt=ZERO)
    market_tradeable: bool = False
    maximum_holding_bars: int | None = Field(default=None, ge=1, le=10000)
    maximum_history_bars: int = Field(default=2500, ge=1, le=10000)
    execution_latency_bars: int = Field(default=0, ge=0, le=10)
    quote_age_stress_seconds: int = Field(default=0, ge=0, le=86400)
    gap_stress_price_buffer: Decimal = Field(default=ZERO, ge=ZERO)
    simulation_start_time: AwareDatetime | None = None
    simulation_end_time: AwareDatetime | None = None
    risk_policy: RiskPolicy = Field(default_factory=RiskPolicy)
    regime_filter_params: RegimeFilterParams | None = None

    @field_validator("simulation_start_time", "simulation_end_time")
    @classmethod
    def normalize_window_times(cls, value: datetime | None) -> datetime | None:
        return value.astimezone(UTC) if value is not None else None

    @model_validator(mode="after")
    def validate_window(self) -> SimulationConfig:
        if (
            self.simulation_start_time is not None
            and self.simulation_end_time is not None
            and self.simulation_start_time >= self.simulation_end_time
        ):
            raise ValueError("Simulation start must be before simulation end")
        return self


class SimulatedFill(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    time: AwareDatetime
    instrument: str
    signed_units: Decimal
    price: Decimal = Field(gt=ZERO)
    commission: Decimal
    slippage_cost: Decimal
    gap_stress_cost: Decimal
    spread_cost_estimate: Decimal | None
    raw_price: Decimal
    slippage_delta: Decimal
    gap_stress_price_delta: Decimal
    protective_stop_price: Decimal = Field(gt=ZERO)
    spread_reference_price: Decimal | None
    spread_reference_mid: Decimal | None
    quote_to_account_rate: Decimal = Field(gt=ZERO)
    conversion_stress_factor: Decimal = Field(ge=1, le=Decimal("2"))
    source: Literal["simulation"] = "simulation"

    @field_validator("time")
    @classmethod
    def normalize_time(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)


class SimulatedTrade(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    instrument: str
    strategy_id: str
    strategy_version: str
    signed_units: Decimal
    entry_time: AwareDatetime
    exit_time: AwareDatetime
    entry_price: Decimal
    exit_price: Decimal
    gross_pnl: Decimal
    entry_commission: Decimal
    exit_commission: Decimal
    financing: Decimal
    net_pnl: Decimal
    exit_reason: str


class SimulatedPosition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    instrument: str
    signed_units: Decimal
    entry_time: AwareDatetime
    entry_price: Decimal
    stop_price: Decimal
    unrealized_pnl: Decimal
    financing_paid: Decimal
    entry_commission: Decimal
    mark_price: Decimal
    mark_time: AwareDatetime


class EquitySnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    time: AwareDatetime
    cash_balance: Decimal
    nav: Decimal
    unrealized_pnl: Decimal
    high_water_nav: Decimal
    gross_notional: Decimal
    signed_units: Decimal
    quote_to_account_rate: Decimal = Field(gt=ZERO)
    conversion_stress_factor: Decimal = Field(ge=1, le=Decimal("2"))


class SimulationRejection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    time: AwareDatetime
    strategy_id: str
    reason_codes: tuple[str, ...]


class SimulationResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: Literal["simulation"] = "simulation"
    instrument: str
    granularity: str
    source: str
    dataset_hash: str
    account_currency: str
    assumption_label: str
    display_precision: int = Field(ge=0, le=10)
    commission_per_unit: Decimal = Field(ge=ZERO)
    slippage_price: Decimal = Field(ge=ZERO)
    gap_stress_price_buffer: Decimal = Field(ge=ZERO)
    quote_to_account_rate: Decimal = Field(gt=ZERO)
    starting_balance: Decimal
    ending_balance: Decimal
    ending_nav: Decimal
    ending_nav_time: AwareDatetime | None
    gross_realized_pnl: Decimal
    commission_total: Decimal
    financing_total: Decimal
    slippage_cost_total: Decimal
    gap_stress_cost_total: Decimal
    spread_cost_total: Decimal | None
    data_gap_count: int
    scheduled_closure_count: int
    fills: tuple[SimulatedFill, ...]
    financing_events: tuple[SimulatedFinancingEvent, ...]
    trades: tuple[SimulatedTrade, ...]
    rejected_signals: tuple[SimulationRejection, ...]
    equity_curve: tuple[EquitySnapshot, ...]
    open_position: SimulatedPosition | None
    termination_reason: Literal["completed", "insolvent"]
    conversion_stress_factor: Decimal = Field(ge=1, le=Decimal("2"))
    assumptions: tuple[str, ...]


@dataclass(frozen=True)
class _PendingEntry:
    signal: Signal
    attempt_date: date
    earliest_fill_time: datetime


@dataclass
class _OpenPosition:
    signal: Signal
    signed_units: Decimal
    entry_time: datetime
    entry_price: Decimal
    stop_price: Decimal
    entry_commission: Decimal
    financing: Decimal = ZERO
    bars_held: int = 0


@dataclass(frozen=True)
class _StopFill:
    price: Decimal
    opening_gap: bool


def run_simulation(
    batch: CandleBatch,
    strategy: Strategy,
    instrument_spec: InstrumentSpec,
    costs: SimulationCosts,
    config: SimulationConfig,
    *,
    checkpoint: Callable[[], None] | None = None,
) -> SimulationResult:
    """Run deterministic local simulation; this function never calls a broker."""
    if checkpoint is not None:
        checkpoint()
    if instrument_spec.name != batch.instrument:
        raise ValueError("Instrument metadata does not match the candle batch")
    conversion = conversion_rate_at(costs, batch.candles[0].time)
    scheduled_times = {event.effective_at for event in costs.financing_schedule}
    batch_times = {candle.time for candle in batch.candles}
    if not scheduled_times.issubset(batch_times):
        raise ValueError("Financing schedule events must align to source candle opens")
    _validate_price_assumptions(batch, costs, config, instrument_spec)
    has_scheduled_cost = any(
        event.long_cost_per_unit_quote != ZERO or event.short_cost_per_unit_quote != ZERO
        for event in costs.financing_schedule
    )
    if (
        costs.financing_per_unit_per_bar > ZERO or has_scheduled_cost
    ) and config.maximum_holding_bars is None:
        raise ValueError("A maximum holding period is required when financing is modeled")
    duration = TIMEFRAME_DURATION[batch.granularity]
    risk_engine = RiskEngine(config.risk_policy)
    regime_filter = (
        RegimeFilter(config.regime_filter_params)
        if config.regime_filter_params is not None
        else None
    )
    cash = config.starting_balance
    high_water_nav = config.starting_balance
    position: _OpenPosition | None = None
    pending_entry: _PendingEntry | None = None
    pending_exit = False
    attempted_dates: list[date] = []
    consecutive_losses = 0
    fills: list[SimulatedFill] = []
    financing_events: list[SimulatedFinancingEvent] = []
    trades: list[SimulatedTrade] = []
    rejections: list[SimulationRejection] = []
    gross_realized = ZERO
    commission_total = ZERO
    financing_total = ZERO
    slippage_total = ZERO
    gap_stress_total = ZERO
    data_gap_count = 0
    scheduled_closure_count = 0
    gap_already_recorded = False
    equity_curve: list[EquitySnapshot] = []
    previous_complete: Candle | None = None
    last_complete: Candle | None = None
    current_utc_day: date | None = None
    daily_anchor_nav = config.starting_balance
    entry_blocked_this_bar = False
    termination_reason: Literal["completed", "insolvent"] = "completed"
    financing_by_time = {event.effective_at: event for event in costs.financing_schedule}
    last_conversion_rate = conversion

    for candle_index, candle in enumerate(batch.candles):
        if checkpoint is not None:
            checkpoint()
        bar_end = candle.time + duration
        if config.simulation_end_time is not None and candle.time >= config.simulation_end_time:
            break
        if config.simulation_start_time is not None and bar_end <= config.simulation_start_time:
            if (
                candle.complete
                and candle.bid is not None
                and candle.ask is not None
                and candle.mid is not None
            ):
                previous_complete = candle
            continue
        if not candle.complete:
            rejections.append(_rejection(bar_end, strategy, ("INCOMPLETE_CANDLE", "DATA_GAP")))
            if not gap_already_recorded:
                data_gap_count += 1
            gap_already_recorded = True
            if pending_entry is not None:
                pending_entry = None
            entry_blocked_this_bar = True
            continue
        if candle.bid is None or candle.ask is None or candle.mid is None:
            rejections.append(_rejection(bar_end, strategy, ("DATA_GAP",)))
            if not gap_already_recorded:
                data_gap_count += 1
            gap_already_recorded = True
            if pending_entry is not None:
                pending_entry = None
            entry_blocked_this_bar = True
            continue

        time_discontinuity = (
            previous_complete is not None and candle.time - previous_complete.time != duration
        )
        scheduled_closure = False
        if previous_complete is not None and time_discontinuity:
            scheduled_closure = batch.market_calendar.is_scheduled_closure_gap(
                previous_complete.time,
                candle.time,
                batch.granularity,
            )
        has_gap = time_discontinuity and not scheduled_closure
        if has_gap and not gap_already_recorded:
            data_gap_count += 1
        if scheduled_closure:
            scheduled_closure_count += 1
        gap_already_recorded = has_gap
        entry_blocked_this_bar = time_discontinuity
        if current_utc_day is None:
            current_utc_day = candle.time.date()
        elif candle.time.date() != current_utc_day:
            if previous_complete is not None:
                daily_anchor_nav = _mark_nav(
                    cash,
                    position,
                    previous_complete,
                    costs,
                    at_time=previous_complete.time + duration,
                )
            current_utc_day = candle.time.date()
        # Do not short-circuit on a close mark until executable protective exits
        # for this candle have been processed.
        bar_end = candle.time + duration
        current_nav = _mark_nav(cash, position, candle, costs, at_time=bar_end)
        last_conversion_rate = conversion_rate_at(costs, bar_end)
        position_at_bar_open = position

        if pending_entry is not None:
            pending = pending_entry
            if time_discontinuity:
                gap_reason = "SCHEDULED_CLOSURE" if scheduled_closure else "DATA_GAP"
                rejections.append(_rejection(bar_end, strategy, (gap_reason, "PENDING_EXPIRED")))
                pending_entry = None
            elif candle.time < pending.earliest_fill_time:
                entry_blocked_this_bar = True
            else:
                open_time = candle.time
                decision = risk_engine.evaluate(
                    _risk_context(
                        signal=pending.signal,
                        quote_time=open_time,
                        quote_price=_entry_quote_price(pending.signal.side, candle),
                        bid_price=candle.bid.open,
                        ask_price=candle.ask.open,
                        nav=current_nav,
                        high_water_nav=high_water_nav,
                        daily_start_nav=daily_anchor_nav,
                        current_margin=ZERO,
                        order_attempts_today=max(
                            attempted_dates.count(pending_entry.attempt_date) - 1, 0
                        ),
                        consecutive_losses=consecutive_losses,
                        instrument_spec=instrument_spec,
                        costs=costs,
                        config=config,
                        granularity=batch.granularity,
                        data_gap=False,
                    )
                )
                if not decision.approved:
                    pending_entry = None
                    rejections.append(
                        _rejection(
                            bar_end,
                            strategy,
                            tuple(reason.value for reason in decision.reason_codes),
                        )
                    )
                    entry_blocked_this_bar = True
                else:
                    proposed_units = decision.signed_units
                    raw_entry = _entry_quote_price(signed_units_side(proposed_units), candle)
                    signed_slippage = (
                        costs.slippage_price if proposed_units > ZERO else -costs.slippage_price
                    )
                    entry_price = _round_executable_price(
                        raw_entry + signed_slippage,
                        is_buy=proposed_units > ZERO,
                        display_precision=instrument_spec.display_precision,
                    )
                    signed_slippage = entry_price - raw_entry
                    entry_conversion = conversion_rate_at(costs, open_time)
                    bounded = _executable_position(
                        proposed_units=proposed_units,
                        entry_price=entry_price,
                        stop_distance=pending.signal.stop_distance,
                        conversion_rate=entry_conversion,
                        nav=current_nav,
                        allowed_loss_budget=decision.allowed_loss_budget,
                        costs=costs,
                        instrument_spec=instrument_spec,
                        config=config,
                        at_time=open_time,
                        granularity=batch.granularity,
                    )
                    if bounded is None or not entry_price.is_finite() or entry_price <= ZERO:
                        raise ValueError(
                            "Approved entry cannot satisfy executable price, size, or risk bounds"
                        )
                    signed_units, stop_price = bounded
                    entry_fee = abs(signed_units) * costs.commission_per_unit
                    slippage_cost = (
                        abs(signed_units)
                        * abs(signed_slippage)
                        * entry_conversion
                        * costs.conversion_stress_factor
                    )
                    spread_cost = _spread_cost_at_open(
                        signed_units,
                        raw_entry,
                        candle,
                        costs,
                        at_time=open_time,
                    )
                    cash -= entry_fee
                    commission_total += entry_fee
                    slippage_total += slippage_cost
                    pending_signal = pending.signal
                    position = _OpenPosition(
                        signal=pending_signal,
                        signed_units=signed_units,
                        entry_time=open_time,
                        entry_price=entry_price,
                        stop_price=stop_price,
                        entry_commission=entry_fee,
                    )
                    pending_entry = None
                    fills.append(
                        SimulatedFill(
                            time=open_time,
                            instrument=batch.instrument,
                            signed_units=signed_units,
                            price=entry_price,
                            commission=entry_fee,
                            slippage_cost=slippage_cost,
                            gap_stress_cost=ZERO,
                            spread_cost_estimate=spread_cost,
                            raw_price=raw_entry,
                            slippage_delta=signed_slippage,
                            gap_stress_price_delta=ZERO,
                            protective_stop_price=stop_price,
                            spread_reference_price=raw_entry,
                            spread_reference_mid=candle.mid.open,
                            quote_to_account_rate=entry_conversion,
                            conversion_stress_factor=costs.conversion_stress_factor,
                        )
                    )

        closed_this_bar = False
        if position is not None:
            if pending_exit:
                cash, fill, trade = _close_position(
                    cash,
                    position,
                    candle,
                    costs,
                    exit_reason="STRATEGY_EXIT",
                    raw_price=_exit_open_price(position.signed_units, candle),
                    spread_reference_mid=candle.mid.open,
                    spread_reference_price=_exit_open_price(position.signed_units, candle),
                    instrument_spec=instrument_spec,
                )
                fills.append(fill)
                trades.append(trade)
                gross_realized += trade.gross_pnl
                commission_total += trade.exit_commission
                slippage_total += fill.slippage_cost
                pending_exit = False
                consecutive_losses = consecutive_losses + 1 if trade.net_pnl < ZERO else 0
                position = None
                closed_this_bar = True
            else:
                stop_fill = _stop_fill_price(
                    position,
                    candle,
                    gap_stress_price_buffer=config.gap_stress_price_buffer,
                )
                if stop_fill is not None:
                    reference_price = (
                        _exit_open_price(position.signed_units, candle)
                        if stop_fill.opening_gap
                        else None
                    )
                    cash, fill, trade = _close_position(
                        cash,
                        position,
                        candle,
                        costs,
                        exit_reason="STOP_LOSS",
                        raw_price=stop_fill.price,
                        spread_reference_mid=candle.mid.open if stop_fill.opening_gap else None,
                        spread_reference_price=reference_price,
                        instrument_spec=instrument_spec,
                    )
                    fills.append(fill)
                    trades.append(trade)
                    gross_realized += trade.gross_pnl
                    commission_total += trade.exit_commission
                    slippage_total += fill.slippage_cost
                    gap_stress_total += fill.gap_stress_cost
                    consecutive_losses = consecutive_losses + 1 if trade.net_pnl < ZERO else 0
                    position = None
                    closed_this_bar = True

        if position is not None and not closed_this_bar:
            scheduled_financing = financing_by_time.get(candle.time)
            if (
                scheduled_financing is not None
                and position_at_bar_open is not None
                and position is position_at_bar_open
            ):
                quote_cost_per_unit = (
                    scheduled_financing.long_cost_per_unit_quote
                    if position.signed_units > ZERO
                    else scheduled_financing.short_cost_per_unit_quote
                )
                conversion_at_event = conversion_rate_at(costs, candle.time)
                conversion_multiplier = (
                    costs.conversion_stress_factor if quote_cost_per_unit > ZERO else Decimal("1")
                )
                financing = (
                    abs(position.signed_units)
                    * quote_cost_per_unit
                    * scheduled_financing.multiplier
                    * conversion_at_event
                    * conversion_multiplier
                )
                financing_events.append(
                    SimulatedFinancingEvent(
                        time=candle.time,
                        signed_units=position.signed_units,
                        account_amount=financing,
                        per_unit_cost_quote=quote_cost_per_unit,
                        per_unit_cost_account=None,
                        multiplier=scheduled_financing.multiplier,
                        conversion_rate=conversion_at_event,
                        source_id=scheduled_financing.source_id,
                    )
                )
            elif not costs.financing_schedule and costs.financing_per_unit_per_bar > ZERO:
                financing = abs(position.signed_units) * costs.financing_per_unit_per_bar
                financing_events.append(
                    SimulatedFinancingEvent(
                        time=candle.time,
                        signed_units=position.signed_units,
                        account_amount=financing,
                        per_unit_cost_quote=None,
                        per_unit_cost_account=costs.financing_per_unit_per_bar,
                        multiplier=Decimal("1"),
                        conversion_rate=None,
                        source_id="per_bar_proxy",
                    )
                )
            else:
                financing = ZERO
            cash -= financing
            position.financing += financing
            financing_total += financing
            position.bars_held += 1
            if (
                config.maximum_holding_bars is not None
                and position.bars_held >= config.maximum_holding_bars
            ):
                pending_exit = True

        current_conversion_rate = conversion_rate_at(costs, bar_end)
        last_conversion_rate = current_conversion_rate
        current_nav = _mark_nav(
            cash,
            position,
            candle,
            costs,
            at_time=bar_end,
            conversion_rate=current_conversion_rate,
        )
        high_water_nav = max(high_water_nav, current_nav)
        last_complete = candle
        unrealized = _mark_unrealized_pnl(
            position,
            candle,
            costs,
            conversion_rate=current_conversion_rate,
        )
        gross_notional = ZERO
        if position is not None:
            gross_notional = (
                abs(position.signed_units)
                * _exit_close_price(position.signed_units, candle)
                * current_conversion_rate
                * costs.conversion_stress_factor
            )
        equity_curve.append(
            EquitySnapshot(
                time=bar_end,
                cash_balance=cash,
                nav=current_nav,
                unrealized_pnl=unrealized,
                high_water_nav=high_water_nav,
                gross_notional=gross_notional,
                signed_units=position.signed_units if position is not None else ZERO,
                quote_to_account_rate=current_conversion_rate,
                conversion_stress_factor=costs.conversion_stress_factor,
            )
        )

        # Record the insolvent state and stop admitting exposure. The final
        # balance/NAV is derived from the loss-making bar, not the preceding one.
        if current_nav <= ZERO:
            rejections.append(_rejection(bar_end, strategy, ("INSOLVENCY",)))
            termination_reason = "insolvent"
            break

        if closed_this_bar or entry_blocked_this_bar or pending_entry is not None:
            previous_complete = candle
            continue
        portfolio = PortfolioView(
            position_units=position.signed_units if position is not None else ZERO,
            bars_held=position.bars_held if position is not None else 0,
            nav=current_nav,
        )
        requested_history = getattr(strategy, "history_lookback", config.maximum_history_bars)
        if config.regime_filter_params is not None:
            requested_history = max(
                requested_history,
                config.regime_filter_params.trend_slow_period * 5 + 1,
                config.regime_filter_params.atr_period + 1,
            )
        history = _history_as_of(
            batch,
            bar_end,
            duration,
            end_index=candle_index,
            maximum_history_bars=max(1, min(requested_history, config.maximum_history_bars)),
        )
        strategy_signal = strategy.on_bar(history, portfolio, as_of=bar_end)
        if isinstance(strategy_signal, StrategyNoEntry):
            rejections.append(_rejection(bar_end, strategy, strategy_signal.reason_codes))
            previous_complete = candle
            continue
        if strategy_signal is None:
            previous_complete = candle
            continue
        if strategy_signal.instrument != batch.instrument or strategy_signal.bar_end_utc != bar_end:
            rejections.append(_rejection(bar_end, strategy, ("STRATEGY_CONFLICT",)))
            previous_complete = candle
            continue
        if position is not None:
            if (
                strategy_signal.side == "FLAT"
                or (strategy_signal.side == "LONG" and position.signed_units < ZERO)
                or (strategy_signal.side == "SHORT" and position.signed_units > ZERO)
            ):
                pending_exit = True
            previous_complete = candle
            continue
        if strategy_signal.side == "FLAT":
            previous_complete = candle
            continue
        if regime_filter is not None:
            assessment = regime_filter.assess(history, as_of=bar_end)
            if not assessment.entry_allowed:
                rejections.append(
                    _rejection(
                        bar_end,
                        strategy,
                        ("REGIME_BLOCKED", *assessment.reason_codes),
                    )
                )
                previous_complete = candle
                continue

        decision = risk_engine.evaluate(
            _risk_context(
                signal=strategy_signal,
                quote_time=bar_end,
                quote_price=_entry_quote_price(strategy_signal.side, candle, close=True),
                bid_price=candle.bid.close,
                ask_price=candle.ask.close,
                nav=current_nav,
                high_water_nav=high_water_nav,
                daily_start_nav=daily_anchor_nav,
                current_margin=ZERO,
                order_attempts_today=attempted_dates.count(bar_end.date()),
                consecutive_losses=consecutive_losses,
                instrument_spec=instrument_spec,
                costs=costs,
                config=config,
                granularity=batch.granularity,
                data_gap=False,
            )
        )
        if not decision.approved:
            rejections.append(
                _rejection(
                    bar_end,
                    strategy,
                    tuple(reason.value for reason in decision.reason_codes),
                )
            )
        else:
            pending_entry = _PendingEntry(
                signal=strategy_signal,
                attempt_date=bar_end.date(),
                earliest_fill_time=(
                    strategy_signal.bar_end_utc + duration * config.execution_latency_bars
                ),
            )
            attempted_dates.append(bar_end.date())
        previous_complete = candle

    if pending_entry is not None and last_complete is not None:
        rejections.append(
            _rejection(
                last_complete.time + duration,
                strategy,
                ("NO_NEXT_BAR",),
            )
        )

    open_position: SimulatedPosition | None = None
    ending_nav = cash
    ending_nav_time: datetime | None = None
    if position is not None and last_complete is not None:
        mark = _exit_close_price(position.signed_units, last_complete)
        ending_nav_time = last_complete.time + duration
        ending_conversion = conversion_rate_at(costs, ending_nav_time)
        last_conversion_rate = ending_conversion
        unrealized_quote = position.signed_units * (mark - position.entry_price)
        unrealized = unrealized_quote * _conversion_for_pnl(
            costs, ending_conversion, unrealized_quote
        )
        ending_nav += unrealized
        open_position = SimulatedPosition(
            instrument=batch.instrument,
            signed_units=position.signed_units,
            entry_time=position.entry_time,
            entry_price=position.entry_price,
            stop_price=position.stop_price,
            unrealized_pnl=unrealized,
            financing_paid=position.financing,
            entry_commission=position.entry_commission,
            mark_price=mark,
            mark_time=last_complete.time + duration,
        )
    return SimulationResult(
        instrument=batch.instrument,
        granularity=batch.granularity,
        source=batch.source,
        dataset_hash=batch.dataset_hash,
        account_currency=costs.account_currency,
        assumption_label=costs.assumption_label,
        display_precision=instrument_spec.display_precision,
        commission_per_unit=costs.commission_per_unit,
        slippage_price=costs.slippage_price,
        gap_stress_price_buffer=config.gap_stress_price_buffer,
        quote_to_account_rate=last_conversion_rate,
        starting_balance=config.starting_balance,
        ending_balance=cash,
        ending_nav=ending_nav,
        ending_nav_time=ending_nav_time
        or (last_complete.time + duration if last_complete is not None else None),
        gross_realized_pnl=gross_realized,
        commission_total=commission_total,
        financing_total=financing_total,
        slippage_cost_total=slippage_total,
        gap_stress_cost_total=gap_stress_total,
        spread_cost_total=(
            sum(
                (fill.spread_cost_estimate or ZERO for fill in fills),
                ZERO,
            )
            if all(fill.spread_cost_estimate is not None for fill in fills)
            else None
        ),
        data_gap_count=data_gap_count,
        scheduled_closure_count=scheduled_closure_count,
        fills=tuple(fills),
        financing_events=tuple(financing_events),
        trades=tuple(trades),
        rejected_signals=tuple(rejections),
        equity_curve=tuple(equity_curve),
        open_position=open_position,
        termination_reason=termination_reason,
        conversion_stress_factor=costs.conversion_stress_factor,
        assumptions=(
            "Only complete bars are eligible for strategy signals.",
            "Signals are evaluated after close and entries fill no earlier than the next bar open.",
            "Known weekly/holiday closures are counted separately; no candles are fabricated.",
            "Long entries use ask and exits use bid; short entries use bid and exits use ask.",
            (
                "Ambiguous bar stop outcomes use the adverse executable path; "
                "gapped stops fill at the opening quote."
            ),
            (
                "Intrabar stop events are timestamped to the candle interval "
                "because OHLC data has no tick time."
            ),
            "Only this explicitly labeled local simulation source produced these fills.",
            "No partial fills, liquidity cap, or explicit external cash flows are modeled.",
            "Daily returns use UTC bar-end dates; first and last observations may be partial days.",
            (
                "Quote conversion uses only published as-of observations; a fixed rate "
                "is a synthetic proxy."
            ),
            (
                "Dated financing applies to positions carried into the aligned candle; "
                "otherwise a per-bar proxy is used."
            ),
            f"Adverse conversion stress factor: {costs.conversion_stress_factor}.",
            f"Maximum holding bars: {config.maximum_holding_bars or 'not configured'}.",
            f"Execution latency bars: {config.execution_latency_bars}.",
            f"Quote age stress seconds: {config.quote_age_stress_seconds}.",
            f"Adverse gap stress price buffer: {config.gap_stress_price_buffer}.",
            "Regime entry filter: "
            + (
                config.regime_filter_params.model_dump_json()
                if config.regime_filter_params is not None
                else "disabled"
            ),
            costs.assumption_label,
        ),
    )


def _validate_price_assumptions(
    batch: CandleBatch,
    costs: SimulationCosts,
    config: SimulationConfig,
    instrument_spec: InstrumentSpec,
) -> None:
    duration = TIMEFRAME_DURATION[batch.granularity]
    active_quotes: list[tuple[CandlePrice, CandlePrice]] = []
    for candle in batch.candles:
        if (
            config.simulation_start_time is not None
            and candle.time + duration <= config.simulation_start_time
        ):
            continue
        if config.simulation_end_time is not None and candle.time >= config.simulation_end_time:
            continue
        if candle.complete and candle.bid is not None and candle.ask is not None:
            active_quotes.append((candle.bid, candle.ask))
    if not active_quotes:
        return
    quote_values = [
        value
        for bid, ask in active_quotes
        for component in (bid, ask)
        for value in (component.open, component.high, component.low, component.close)
    ]
    tick = Decimal("1").scaleb(-instrument_spec.display_precision)
    if any(value != value.quantize(tick) for value in quote_values):
        raise ValueError("Source executable prices exceed instrument display precision")
    if costs.slippage_price >= min(quote_values):
        raise ValueError("Slippage assumption could create a nonpositive executable price")
    lowest_bid_open = min(bid.open for bid, _ask in active_quotes)
    if config.gap_stress_price_buffer + costs.slippage_price >= lowest_bid_open:
        raise ValueError("Gap stress assumption could create a nonpositive executable price")


def _round_executable_price(
    price: Decimal,
    *,
    is_buy: bool,
    display_precision: int,
) -> Decimal:
    tick = Decimal("1").scaleb(-display_precision)
    return price.quantize(tick, rounding=ROUND_CEILING if is_buy else ROUND_FLOOR)


def _risk_context(
    *,
    signal: Signal,
    quote_time: datetime,
    quote_price: Decimal,
    bid_price: Decimal,
    ask_price: Decimal,
    nav: Decimal,
    high_water_nav: Decimal,
    daily_start_nav: Decimal,
    current_margin: Decimal,
    order_attempts_today: int,
    consecutive_losses: int,
    instrument_spec: InstrumentSpec,
    costs: SimulationCosts,
    config: SimulationConfig,
    granularity: str,
    data_gap: bool,
) -> RiskContext:
    conversion = conversion_rate_at(costs, quote_time)
    conservative_conversion = conversion * costs.conversion_stress_factor
    notional_per_unit = quote_price * conservative_conversion
    margin_per_unit = notional_per_unit * instrument_spec.margin_rate
    additional_cost = costs.commission_per_unit * Decimal("2")
    slippage_buffer = costs.slippage_price.quantize(
        Decimal("1").scaleb(-instrument_spec.display_precision),
        rounding=ROUND_CEILING,
    ) + (
        Decimal("1").scaleb(-instrument_spec.display_precision)
        if costs.slippage_price > ZERO
        else ZERO
    )
    additional_cost += slippage_buffer * conservative_conversion * Decimal("2")
    additional_cost += config.gap_stress_price_buffer * conservative_conversion
    if config.maximum_holding_bars is not None and not costs.financing_schedule:
        additional_cost += costs.financing_per_unit_per_bar * config.maximum_holding_bars
    elif config.maximum_holding_bars is not None:
        hold_end = quote_time + TIMEFRAME_DURATION[granularity] * config.maximum_holding_bars
        for event in costs.financing_schedule:
            if event.published_at <= quote_time and quote_time < event.effective_at <= hold_end:
                quote_cost = (
                    event.long_cost_per_unit_quote
                    if signal.side == "LONG"
                    else event.short_cost_per_unit_quote
                )
                if quote_cost > ZERO:
                    additional_cost += quote_cost * event.multiplier * conservative_conversion
    observed_quote_time = quote_time - timedelta(seconds=config.quote_age_stress_seconds)
    return RiskContext(
        signal=signal,
        execution_mode="simulation",
        local_research_run=True,
        paused=False,
        now=quote_time,
        quote_time=observed_quote_time,
        nav=nav,
        day_start_nav=daily_start_nav,
        high_water_nav_adjusted=high_water_nav,
        open_and_reserved_stop_risk=ZERO,
        gross_notional=ZERO,
        open_positions=0,
        order_attempts_today=order_attempts_today,
        consecutive_losses=consecutive_losses,
        price=quote_price,
        spread=ask_price - bid_price,
        quote_to_account_rate=conservative_conversion,
        additional_cost_per_unit=additional_cost,
        notional_per_unit_account=notional_per_unit,
        margin_per_unit_account=margin_per_unit,
        current_margin=current_margin,
        minimum_trade_size=instrument_spec.minimum_trade_size,
        trade_units_precision=instrument_spec.trade_units_precision,
        market_tradeable=config.market_tradeable,
        stream_healthy=True,
        database_available=False,
        data_gap=data_gap,
        duplicate=False,
        instrument_allowed=True,
        strategy_conflict=False,
        unresolved_order=False,
        account_matches=True,
    )


def _executable_position(
    *,
    proposed_units: Decimal,
    entry_price: Decimal,
    stop_distance: Decimal | None,
    conversion_rate: Decimal,
    nav: Decimal,
    allowed_loss_budget: Decimal,
    costs: SimulationCosts,
    instrument_spec: InstrumentSpec,
    config: SimulationConfig,
    at_time: datetime,
    granularity: str,
) -> tuple[Decimal, Decimal] | None:
    if stop_distance is None or entry_price <= ZERO or conversion_rate <= ZERO:
        return None
    is_long = proposed_units > ZERO
    tick = Decimal("1").scaleb(-instrument_spec.display_precision)
    raw_stop = entry_price - stop_distance if is_long else entry_price + stop_distance
    stop_price = raw_stop.quantize(tick, rounding=ROUND_FLOOR if is_long else ROUND_CEILING)
    if stop_price <= ZERO:
        return None

    conversion = conversion_rate * costs.conversion_stress_factor
    additional_cost = (
        costs.commission_per_unit * Decimal("2")
        + (
            costs.slippage_price.quantize(
                Decimal("1").scaleb(-instrument_spec.display_precision),
                rounding=ROUND_CEILING,
            )
            + (
                Decimal("1").scaleb(-instrument_spec.display_precision)
                if costs.slippage_price > ZERO
                else ZERO
            )
        )
        * conversion
        * Decimal("2")
        + config.gap_stress_price_buffer * conversion
    )
    if config.maximum_holding_bars is not None and not costs.financing_schedule:
        additional_cost += costs.financing_per_unit_per_bar * config.maximum_holding_bars
    elif config.maximum_holding_bars is not None:
        horizon = at_time + TIMEFRAME_DURATION[granularity] * config.maximum_holding_bars
        side = "long_cost_per_unit_quote" if is_long else "short_cost_per_unit_quote"
        additional_cost += sum(
            (
                max(getattr(event, side), ZERO) * event.multiplier * conversion
                for event in costs.financing_schedule
                if event.published_at <= at_time and at_time < event.effective_at <= horizon
            ),
            ZERO,
        )
    unit_risk = abs(entry_price - stop_price) * conversion + additional_cost
    if unit_risk <= ZERO:
        return None

    quantum = Decimal("1").scaleb(-instrument_spec.trade_units_precision)
    unit_limit = abs(proposed_units)
    if instrument_spec.maximum_order_units is not None:
        unit_limit = min(unit_limit, instrument_spec.maximum_order_units)
    if instrument_spec.maximum_position_size is not None:
        unit_limit = min(unit_limit, instrument_spec.maximum_position_size)
    unit_limit = min(unit_limit, allowed_loss_budget / unit_risk)

    conservative_notional_price = max(entry_price, stop_price)
    notional_per_unit = conservative_notional_price * conversion
    notional_budget = nav * config.risk_policy.max_gross_notional_fraction
    margin_budget = nav * config.risk_policy.max_margin_utilization_fraction
    unit_limit = min(
        unit_limit,
        notional_budget / notional_per_unit,
        margin_budget / (notional_per_unit * instrument_spec.margin_rate),
    )
    units = unit_limit.quantize(quantum, rounding=ROUND_DOWN)
    if (
        units < instrument_spec.minimum_trade_size
        or units * unit_risk > allowed_loss_budget
        or units * notional_per_unit > notional_budget
        or units * notional_per_unit * instrument_spec.margin_rate > margin_budget
    ):
        return None
    return (units if is_long else -units), stop_price


def _history_as_of(
    batch: CandleBatch,
    as_of: datetime,
    duration: timedelta,
    *,
    end_index: int,
    maximum_history_bars: int,
) -> CandleHistoryView:
    trailing: list[Candle] = []
    cursor = end_index
    while cursor >= 0 and len(trailing) < maximum_history_bars:
        candle = batch.candles[cursor]
        cursor -= 1
        if candle.time + duration > as_of:
            continue
        if not candle.complete or candle.bid is None or candle.ask is None or candle.mid is None:
            break
        if (
            trailing
            and trailing[-1].time - candle.time != duration
            and not batch.market_calendar.is_scheduled_closure_gap(
                candle.time,
                trailing[-1].time,
                batch.granularity,
            )
        ):
            break
        trailing.append(candle)
    trailing.reverse()
    return CandleHistoryView(
        instrument=batch.instrument,
        granularity=batch.granularity,
        candles=tuple(trailing),
        market_calendar=batch.market_calendar,
    )


def _entry_quote_price(
    side: str,
    candle: Candle,
    *,
    close: bool = False,
) -> Decimal:
    if candle.bid is None or candle.ask is None:
        raise ValueError("Both bid and ask are required for a simulated fill")
    if side == "LONG":
        return candle.ask.close if close else candle.ask.open
    return candle.bid.close if close else candle.bid.open


def signed_units_side(units: Decimal) -> Literal["LONG", "SHORT"]:
    return "LONG" if units > ZERO else "SHORT"


def _exit_open_price(units: Decimal, candle: Candle) -> Decimal:
    if candle.bid is None or candle.ask is None:
        raise ValueError("Both bid and ask are required for a simulated exit")
    return candle.bid.open if units > ZERO else candle.ask.open


def _exit_close_price(units: Decimal, candle: Candle) -> Decimal:
    if candle.bid is None or candle.ask is None:
        raise ValueError("Both bid and ask are required for a simulated mark")
    return candle.bid.close if units > ZERO else candle.ask.close


def _stop_fill_price(
    position: _OpenPosition,
    candle: Candle,
    *,
    gap_stress_price_buffer: Decimal,
) -> _StopFill | None:
    if candle.bid is None or candle.ask is None:
        return None
    if position.signed_units > ZERO:
        if candle.bid.open <= position.stop_price:
            return _StopFill(candle.bid.open - gap_stress_price_buffer, opening_gap=True)
        if candle.bid.low <= position.stop_price:
            return _StopFill(position.stop_price, opening_gap=False)
    else:
        if candle.ask.open >= position.stop_price:
            return _StopFill(candle.ask.open + gap_stress_price_buffer, opening_gap=True)
        if candle.ask.high >= position.stop_price:
            return _StopFill(position.stop_price, opening_gap=False)
    return None


def _close_position(
    cash: Decimal,
    position: _OpenPosition,
    candle: Candle,
    costs: SimulationCosts,
    *,
    exit_reason: str,
    raw_price: Decimal,
    spread_reference_mid: Decimal | None,
    spread_reference_price: Decimal | None,
    instrument_spec: InstrumentSpec,
) -> tuple[Decimal, SimulatedFill, SimulatedTrade]:
    conversion = conversion_rate_at(costs, candle.time)
    signed_slippage = (
        -costs.slippage_price if position.signed_units > ZERO else costs.slippage_price
    )
    exit_price = _round_executable_price(
        raw_price + signed_slippage,
        is_buy=position.signed_units < ZERO,
        display_precision=instrument_spec.display_precision,
    )
    signed_slippage = exit_price - raw_price
    if not exit_price.is_finite() or exit_price <= ZERO:
        raise ValueError("A simulated fill must have a positive finite executable price")
    exit_fee = abs(position.signed_units) * costs.commission_per_unit
    slippage_cost = (
        abs(position.signed_units)
        * abs(signed_slippage)
        * conversion
        * costs.conversion_stress_factor
    )
    gap_stress_price_delta = (
        raw_price - spread_reference_price if spread_reference_price is not None else ZERO
    )
    gap_stress_cost = (
        abs(position.signed_units)
        * abs(gap_stress_price_delta)
        * conversion
        * costs.conversion_stress_factor
    )
    spread_cost = (
        abs(position.signed_units)
        * abs(spread_reference_price - spread_reference_mid)
        * conversion
        * costs.conversion_stress_factor
        if spread_reference_price is not None and spread_reference_mid is not None
        else None
    )
    gross_quote = position.signed_units * (exit_price - position.entry_price)
    gross = gross_quote * _conversion_for_pnl(costs, conversion, gross_quote)
    net = gross - position.entry_commission - exit_fee - position.financing
    fill = SimulatedFill(
        time=candle.time,
        instrument=position.signal.instrument,
        signed_units=-position.signed_units,
        price=exit_price,
        commission=exit_fee,
        slippage_cost=slippage_cost,
        gap_stress_cost=gap_stress_cost,
        spread_cost_estimate=spread_cost,
        raw_price=raw_price,
        slippage_delta=signed_slippage,
        gap_stress_price_delta=gap_stress_price_delta,
        protective_stop_price=position.stop_price,
        spread_reference_price=spread_reference_price,
        spread_reference_mid=spread_reference_mid,
        quote_to_account_rate=conversion,
        conversion_stress_factor=costs.conversion_stress_factor,
    )
    trade = SimulatedTrade(
        instrument=position.signal.instrument,
        strategy_id=position.signal.strategy_id,
        strategy_version=position.signal.strategy_version,
        signed_units=position.signed_units,
        entry_time=position.entry_time,
        exit_time=candle.time,
        entry_price=position.entry_price,
        exit_price=exit_price,
        gross_pnl=gross,
        entry_commission=position.entry_commission,
        exit_commission=exit_fee,
        financing=position.financing,
        net_pnl=net,
        exit_reason=exit_reason,
    )
    return cash + gross - exit_fee, fill, trade


def _spread_cost_at_open(
    signed_units: Decimal,
    raw_price: Decimal,
    candle: Candle,
    costs: SimulationCosts,
    *,
    at_time: datetime,
) -> Decimal | None:
    if candle.mid is None:
        return None
    conversion = conversion_rate_at(costs, at_time)
    return (
        abs(signed_units)
        * abs(raw_price - candle.mid.open)
        * conversion
        * costs.conversion_stress_factor
    )


def _mark_nav(
    cash: Decimal,
    position: _OpenPosition | None,
    candle: Candle,
    costs: SimulationCosts,
    *,
    at_time: datetime,
    conversion_rate: Decimal | None = None,
) -> Decimal:
    unrealized = _mark_unrealized_pnl(
        position,
        candle,
        costs,
        conversion_rate=conversion_rate or conversion_rate_at(costs, at_time),
    )
    return cash + unrealized


def _mark_unrealized_pnl(
    position: _OpenPosition | None,
    candle: Candle,
    costs: SimulationCosts,
    *,
    conversion_rate: Decimal,
) -> Decimal:
    if position is None or candle.bid is None or candle.ask is None:
        return ZERO
    mark = _exit_close_price(position.signed_units, candle)
    unrealized_quote = position.signed_units * (mark - position.entry_price)
    return unrealized_quote * _conversion_for_pnl(costs, conversion_rate, unrealized_quote)


def _rejection(
    time: datetime,
    strategy: Strategy,
    reason_codes: tuple[str, ...],
) -> SimulationRejection:
    return SimulationRejection(
        time=time,
        strategy_id=strategy.strategy_id,
        reason_codes=reason_codes,
    )
