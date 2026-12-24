"""Closed-bar local simulator with next-bar fills and adverse stop gaps."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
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
from backend.market_data.schemas import Candle, CandleBatch
from backend.risk.engine import RiskContext, RiskEngine, RiskPolicy
from backend.strategies.baselines import (
    TIMEFRAME_DURATION,
    RegimeFilter,
    RegimeFilterParams,
    Strategy,
)

ZERO = Decimal("0")


class SimulationCosts(BaseModel):
    """All cost terms are explicit, including test-only zero assumptions."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    account_currency: str = Field(min_length=3, max_length=3)
    quote_to_account_rate: Decimal | None = Field(default=None, gt=ZERO)
    commission_per_unit: Decimal = Field(ge=ZERO)
    slippage_price: Decimal = Field(ge=ZERO)
    financing_per_unit_per_bar: Decimal = Field(ge=ZERO)
    assumption_label: str = Field(min_length=8, max_length=240)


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
    trades: tuple[SimulatedTrade, ...]
    rejected_signals: tuple[SimulationRejection, ...]
    equity_curve: tuple[EquitySnapshot, ...]
    open_position: SimulatedPosition | None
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
) -> SimulationResult:
    """Run deterministic local simulation; this function never calls a broker."""
    if instrument_spec.name != batch.instrument:
        raise ValueError("Instrument metadata does not match the candle batch")
    if costs.quote_to_account_rate is None:
        raise ValueError("Quote-to-account conversion is required for simulation")
    conversion = costs.quote_to_account_rate
    if costs.financing_per_unit_per_bar > ZERO and config.maximum_holding_bars is None:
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

    for candle_index, candle in enumerate(batch.candles):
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
                daily_anchor_nav = _mark_nav(cash, position, previous_complete, costs)
            current_utc_day = candle.time.date()
        # An adverse gap can make NAV negative *before* the protective stop is
        # processed. Never discard that bar or its loss before settlement.
        current_nav = _mark_nav(cash, position, candle, costs)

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
                    signed_units = decision.signed_units
                    raw_entry = _entry_quote_price(signed_units_side(signed_units), candle)
                    signed_slippage = (
                        costs.slippage_price if signed_units > ZERO else -costs.slippage_price
                    )
                    entry_price = raw_entry + signed_slippage
                    entry_fee = abs(signed_units) * costs.commission_per_unit
                    slippage_cost = (
                        abs(signed_units) * costs.slippage_price * costs.quote_to_account_rate
                    )
                    spread_cost = _spread_cost_at_open(signed_units, raw_entry, candle, costs)
                    cash -= entry_fee
                    commission_total += entry_fee
                    slippage_total += slippage_cost
                    stop_distance = pending.signal.stop_distance
                    if stop_distance is None:
                        raise RuntimeError("Approved entry does not have a stop distance")
                    pending_signal = pending.signal
                    position = _OpenPosition(
                        signal=pending_signal,
                        signed_units=signed_units,
                        entry_time=open_time,
                        entry_price=entry_price,
                        stop_price=(
                            entry_price - stop_distance
                            if signed_units > ZERO
                            else entry_price + stop_distance
                        ),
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
                    gap_stress_cost=ZERO,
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
                    gap_stress_cost = (
                        abs(position.signed_units)
                        * config.gap_stress_price_buffer
                        * costs.quote_to_account_rate
                        if stop_fill.opening_gap
                        else ZERO
                    )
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
                        gap_stress_cost=gap_stress_cost,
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
            financing = abs(position.signed_units) * costs.financing_per_unit_per_bar
            cash -= financing
            position.financing += financing
            financing_total += financing
            position.bars_held += 1
            if (
                config.maximum_holding_bars is not None
                and position.bars_held >= config.maximum_holding_bars
            ):
                pending_exit = True

        current_nav = _mark_nav(cash, position, candle, costs)
        high_water_nav = max(high_water_nav, current_nav)
        last_complete = candle
        unrealized = current_nav - cash
        gross_notional = ZERO
        if position is not None:
            gross_notional = (
                abs(position.signed_units)
                * _exit_close_price(position.signed_units, candle)
                * costs.quote_to_account_rate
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
            )
        )

        # Record the insolvent state and stop admitting exposure. The final
        # balance/NAV is derived from the loss-making bar, not the preceding one.
        if current_nav <= ZERO:
            rejections.append(_rejection(bar_end, strategy, ("INSOLVENCY",)))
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
        unrealized = (
            position.signed_units * (mark - position.entry_price) * costs.quote_to_account_rate
        )
        ending_nav += unrealized
        ending_nav_time = last_complete.time + duration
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
        quote_to_account_rate=conversion,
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
        trades=tuple(trades),
        rejected_signals=tuple(rejections),
        equity_curve=tuple(equity_curve),
        open_position=open_position,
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
    data_gap: bool,
) -> RiskContext:
    conversion = costs.quote_to_account_rate
    notional_per_unit = quote_price * conversion if conversion is not None else None
    margin_per_unit = (
        notional_per_unit * instrument_spec.margin_rate if notional_per_unit is not None else None
    )
    additional_cost = costs.commission_per_unit * Decimal("2")
    if conversion is not None:
        additional_cost += costs.slippage_price * conversion * Decimal("2")
        additional_cost += config.gap_stress_price_buffer * conversion
    if config.maximum_holding_bars is not None:
        additional_cost += costs.financing_per_unit_per_bar * config.maximum_holding_bars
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
        quote_to_account_rate=conversion,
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


def _history_as_of(
    batch: CandleBatch,
    as_of: datetime,
    duration: timedelta,
    *,
    end_index: int,
    maximum_history_bars: int,
) -> CandleBatch:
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
    return CandleBatch.build(
        instrument=batch.instrument,
        granularity=batch.granularity,
        source=batch.source,
        candles=tuple(trailing),
        calendar=batch.market_calendar,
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
    gap_stress_cost: Decimal,
) -> tuple[Decimal, SimulatedFill, SimulatedTrade]:
    conversion = costs.quote_to_account_rate
    if conversion is None:
        raise ValueError("Quote-to-account conversion is required for simulation")
    signed_slippage = (
        -costs.slippage_price if position.signed_units > ZERO else costs.slippage_price
    )
    exit_price = raw_price + signed_slippage
    if not exit_price.is_finite() or exit_price <= ZERO:
        raise ValueError("A simulated fill must have a positive finite executable price")
    exit_fee = abs(position.signed_units) * costs.commission_per_unit
    slippage_cost = abs(position.signed_units) * costs.slippage_price * conversion
    spread_cost = (
        abs(position.signed_units) * abs(spread_reference_price - spread_reference_mid) * conversion
        if spread_reference_price is not None and spread_reference_mid is not None
        else None
    )
    gross = position.signed_units * (exit_price - position.entry_price) * conversion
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
) -> Decimal | None:
    if candle.mid is None or costs.quote_to_account_rate is None:
        return None
    return abs(signed_units) * abs(raw_price - candle.mid.open) * costs.quote_to_account_rate


def _mark_nav(
    cash: Decimal,
    position: _OpenPosition | None,
    candle: Candle,
    costs: SimulationCosts,
) -> Decimal:
    if position is None or candle.bid is None or candle.ask is None:
        return cash
    conversion = costs.quote_to_account_rate
    if conversion is None:
        return cash
    mark = _exit_close_price(position.signed_units, candle)
    return cash + position.signed_units * (mark - position.entry_price) * conversion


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
