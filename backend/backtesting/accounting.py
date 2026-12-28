"""Independent replay of fill, financing, and terminal mark events."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from pydantic import BaseModel, ConfigDict

from backend.domain.instruments import InstrumentSpec
from backend.market_data.schemas import CandleBatch
from backend.simulation.engine import (
    EquitySnapshot,
    SimulatedFill,
    SimulatedFinancingEvent,
    SimulationCosts,
    SimulationResult,
)
from backend.strategies.baselines import TIMEFRAME_DURATION

ZERO = Decimal("0")


class AccountingReconciliation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    expected_ending_balance: Decimal
    reported_ending_balance: Decimal
    balance_difference: Decimal
    expected_ending_nav: Decimal
    reported_ending_nav: Decimal
    nav_difference: Decimal
    gross_pnl_difference: Decimal
    commission_difference: Decimal
    financing_difference: Decimal
    slippage_difference: Decimal
    gap_stress_difference: Decimal
    spread_estimate_difference: Decimal | None
    fills_replayed: int
    trades_replayed: int
    snapshots_replayed: int
    passed: bool


@dataclass
class _ReplayPosition:
    signed_units: Decimal
    entry_time: datetime
    entry_price: Decimal
    stop_price: Decimal
    entry_commission: Decimal
    financing: Decimal = ZERO


def reconcile_simulation_accounting(
    result: SimulationResult,
    batch: CandleBatch,
    costs: SimulationCosts,
    instrument_spec: InstrumentSpec,
) -> AccountingReconciliation:
    """Rebuild the account path from signed fills, dated financing, and source marks."""
    if (
        result.dataset_hash != batch.dataset_hash
        or result.instrument != batch.instrument
        or result.granularity != batch.granularity
        or result.commission_per_unit != costs.commission_per_unit
        or result.slippage_price != costs.slippage_price
        or result.display_precision != instrument_spec.display_precision
        or instrument_spec.name != batch.instrument
        or result.account_currency != costs.account_currency
        or result.assumption_label != costs.assumption_label
        or result.conversion_stress_factor != costs.conversion_stress_factor
    ):
        raise ValueError("Simulation result does not match its immutable source dataset")
    tick = Decimal("1").scaleb(-instrument_spec.display_precision)
    duration = TIMEFRAME_DURATION[batch.granularity]
    candles = {candle.time: candle for candle in batch.candles}
    if [fill.time for fill in result.fills] != sorted(fill.time for fill in result.fills):
        raise ValueError("Simulation fills are not chronologically ordered")
    if [event.time for event in result.financing_events] != sorted(
        event.time for event in result.financing_events
    ):
        raise ValueError("Financing events are not chronologically ordered")
    fills_by_time: dict[datetime, list[SimulatedFill]] = {}
    for fill in result.fills:
        if fill.time not in candles:
            raise ValueError("Simulation fill timestamp is absent from source candles")
        fills_by_time.setdefault(fill.time, []).append(fill)
    financing_by_time: dict[datetime, list[SimulatedFinancingEvent]] = {}
    for event in result.financing_events:
        if event.time not in candles:
            raise ValueError("Financing event timestamp is absent from source candles")
        financing_by_time.setdefault(event.time, []).append(event)
    snapshots_by_open_time: dict[datetime, EquitySnapshot] = {}
    for stored_snapshot in result.equity_curve:
        open_time = stored_snapshot.time - duration
        if open_time not in candles or open_time in snapshots_by_open_time:
            raise ValueError("Equity snapshot timestamp is not a unique source bar end")
        source_bar = candles[open_time]
        if not source_bar.complete or source_bar.bid is None or source_bar.ask is None:
            raise ValueError("Equity snapshot has no complete executable source mark")
        snapshots_by_open_time[open_time] = stored_snapshot
    replay_source_times = set(fills_by_time) | set(financing_by_time) | set(snapshots_by_open_time)
    if any(
        value != value.quantize(tick)
        for source_time in replay_source_times
        for component in (candles[source_time].bid, candles[source_time].ask)
        if component is not None
        for value in (component.open, component.high, component.low, component.close)
    ):
        raise ValueError("Source executable quote exceeds instrument display precision")
    if snapshots_by_open_time:
        first_snapshot = min(snapshots_by_open_time)
        last_snapshot = max(snapshots_by_open_time)
        for candle in batch.candles:
            if (
                first_snapshot <= candle.time <= last_snapshot
                and candle.complete
                and candle.bid is not None
                and candle.ask is not None
                and candle.time not in snapshots_by_open_time
            ):
                raise ValueError("Simulation is missing a complete-bar equity snapshot")

    cash = result.starting_balance
    high_water = result.starting_balance
    position: _ReplayPosition | None = None
    expected_gross = ZERO
    expected_commission = ZERO
    expected_financing = ZERO
    expected_slippage = ZERO
    expected_gap_stress = ZERO
    spread_values: list[Decimal | None] = []
    reconstructed_trades: list[dict[str, Decimal | datetime]] = []
    snapshots_replayed = 0
    final_nav = cash
    final_time: datetime | None = None

    for candle in batch.candles:
        for fill in fills_by_time.get(candle.time, []):
            conversion = _expected_conversion_rate(costs, fill.time)
            if (
                fill.instrument != batch.instrument
                or fill.quote_to_account_rate != conversion
                or fill.conversion_stress_factor != costs.conversion_stress_factor
                or fill.price <= ZERO
                or fill.raw_price <= ZERO
                or fill.commission < ZERO
                or fill.slippage_cost < ZERO
                or fill.gap_stress_cost < ZERO
                or abs(fill.gap_stress_price_delta) > result.gap_stress_price_buffer
            ):
                raise ValueError("Simulation fill contains invalid source or cost metadata")
            expected_price = (
                fill.raw_price
                + (costs.slippage_price if fill.signed_units > ZERO else -costs.slippage_price)
            ).quantize(
                tick,
                rounding=(ROUND_CEILING if fill.signed_units > ZERO else ROUND_FLOOR),
            )
            expected_delta = expected_price - fill.raw_price
            if (
                fill.signed_units == ZERO
                or fill.slippage_delta != expected_delta
                or fill.price != expected_price
                or abs(fill.slippage_delta) < costs.slippage_price
                or fill.commission != abs(fill.signed_units) * costs.commission_per_unit
            ):
                raise ValueError("Simulation fill does not reconcile to executable costs")
            expected_slippage_cost = (
                abs(fill.signed_units)
                * abs(expected_delta)
                * conversion
                * costs.conversion_stress_factor
            )
            expected_gap_cost = (
                abs(fill.signed_units)
                * abs(fill.gap_stress_price_delta)
                * conversion
                * costs.conversion_stress_factor
            )
            if fill.slippage_cost != expected_slippage_cost:
                raise ValueError("Per-fill slippage costs do not reconcile")
            if fill.gap_stress_cost != expected_gap_cost:
                raise ValueError("Per-fill gap stress costs do not reconcile")
            if (fill.spread_reference_price is None) != (fill.spread_reference_mid is None):
                raise ValueError("Simulation spread attribution has incomplete source marks")
            expected_spread: Decimal | None = None
            if fill.spread_reference_price is not None and fill.spread_reference_mid is not None:
                expected_spread = (
                    abs(fill.signed_units)
                    * abs(fill.spread_reference_price - fill.spread_reference_mid)
                    * conversion
                    * costs.conversion_stress_factor
                )
            if fill.spread_cost_estimate != expected_spread:
                raise ValueError("Simulation spread estimate differs from recorded source marks")
            spread_values.append(expected_spread)
            expected_slippage += (
                abs(fill.signed_units)
                * abs(fill.slippage_delta)
                * conversion
                * costs.conversion_stress_factor
            )
            expected_gap_stress += (
                abs(fill.signed_units)
                * abs(fill.gap_stress_price_delta)
                * conversion
                * costs.conversion_stress_factor
            )
            expected_commission += fill.commission

            if position is None:
                if fill.gap_stress_price_delta != ZERO:
                    raise ValueError("An opening fill cannot include stop-gap stress")
                if candle.bid is None or candle.ask is None or candle.mid is None:
                    raise ValueError("An opening fill has no executable source quote")
                expected_raw = candle.ask.open if fill.signed_units > ZERO else candle.bid.open
                if (
                    fill.raw_price != expected_raw
                    or fill.spread_reference_price != expected_raw
                    or fill.spread_reference_mid != candle.mid.open
                ):
                    raise ValueError("Opening fill does not match its source quote")
                position = _ReplayPosition(
                    signed_units=fill.signed_units,
                    entry_time=fill.time,
                    entry_price=fill.price,
                    stop_price=fill.protective_stop_price,
                    entry_commission=fill.commission,
                )
                if (
                    fill.protective_stop_price <= ZERO
                    or fill.protective_stop_price != fill.protective_stop_price.quantize(tick)
                    or (fill.signed_units > ZERO and fill.protective_stop_price >= fill.price)
                    or (fill.signed_units < ZERO and fill.protective_stop_price <= fill.price)
                ):
                    raise ValueError("Opening fill has an invalid or unaligned protective stop")
                cash -= fill.commission
            else:
                if fill.signed_units != -position.signed_units:
                    raise ValueError("Fills do not close the reconstructed position exactly")
                if fill.protective_stop_price != position.stop_price:
                    raise ValueError("Closing fill protective stop differs from its opening event")
                if fill.spread_reference_price is None and (
                    fill.raw_price != position.stop_price or fill.gap_stress_price_delta != ZERO
                ):
                    raise ValueError("Intrabar stop fill differs from its recorded stop")
                if fill.spread_reference_price is not None:
                    if candle.bid is None or candle.ask is None or candle.mid is None:
                        raise ValueError("Exit spread reference has no source candle")
                    expected_open = (
                        candle.bid.open if position.signed_units > ZERO else candle.ask.open
                    )
                    if (
                        fill.spread_reference_price != expected_open
                        or fill.spread_reference_mid != candle.mid.open
                    ):
                        raise ValueError("Exit spread reference differs from the source open quote")
                    if fill.raw_price != expected_open:
                        expected_gap_delta = (
                            -result.gap_stress_price_buffer
                            if position.signed_units > ZERO
                            else result.gap_stress_price_buffer
                        )
                        stop_was_gapped = (
                            expected_open <= position.stop_price
                            if position.signed_units > ZERO
                            else expected_open >= position.stop_price
                        )
                        if (
                            not stop_was_gapped
                            or fill.gap_stress_price_delta != expected_gap_delta
                            or fill.raw_price != expected_open + expected_gap_delta
                        ):
                            raise ValueError(
                                "Opening-gap stop fill differs from its bounded stress"
                            )
                    elif fill.gap_stress_price_delta != ZERO:
                        raise ValueError("Unstressed open-quote fill contains a gap stress delta")
                quote_pnl = position.signed_units * (fill.price - position.entry_price)
                pnl_conversion = conversion * (
                    costs.conversion_stress_factor if quote_pnl < ZERO else Decimal("1")
                )
                gross = quote_pnl * pnl_conversion
                cash += gross - fill.commission
                expected_gross += gross
                net = gross - position.entry_commission - fill.commission - position.financing
                reconstructed_trades.append(
                    {
                        "entry_time": position.entry_time,
                        "exit_time": fill.time,
                        "signed_units": position.signed_units,
                        "entry_price": position.entry_price,
                        "exit_price": fill.price,
                        "gross_pnl": gross,
                        "entry_commission": position.entry_commission,
                        "exit_commission": fill.commission,
                        "financing": position.financing,
                        "net_pnl": net,
                    }
                )
                position = None

        for event in financing_by_time.get(candle.time, []):
            if position is None or event.signed_units != position.signed_units:
                raise ValueError("Financing event does not match an open reconstructed position")
            expected_amount = _replay_financing_amount(event, costs, position.signed_units)
            if event.account_amount != expected_amount:
                raise ValueError("Financing event does not reconcile to its dated schedule")
            cash -= expected_amount
            position.financing += expected_amount
            expected_financing += expected_amount
        if len(financing_by_time.get(candle.time, [])) > 1:
            raise ValueError("Multiple financing events occupy one candle")

        equity_snapshot = snapshots_by_open_time.get(candle.time)
        if equity_snapshot is None:
            continue
        snapshot_rate = _expected_conversion_rate(costs, equity_snapshot.time)
        if equity_snapshot.quote_to_account_rate != snapshot_rate:
            raise ValueError("Equity snapshot uses a conversion rate not available as of its time")
        if equity_snapshot.conversion_stress_factor != costs.conversion_stress_factor:
            raise ValueError("Equity snapshot conversion stress does not match frozen costs")
        unrealized = ZERO
        gross_notional = ZERO
        if position is not None:
            if candle.bid is None or candle.ask is None:
                raise ValueError("Open position has no executable source mark")
            mark = candle.bid.close if position.signed_units > ZERO else candle.ask.close
            quote_unrealized = position.signed_units * (mark - position.entry_price)
            pnl_rate = snapshot_rate * (
                costs.conversion_stress_factor if quote_unrealized < ZERO else Decimal("1")
            )
            unrealized = quote_unrealized * pnl_rate
            gross_notional = (
                abs(position.signed_units) * mark * snapshot_rate * costs.conversion_stress_factor
            )
        nav = cash + unrealized
        high_water = max(high_water, nav)
        if (
            equity_snapshot.cash_balance != cash
            or equity_snapshot.unrealized_pnl != unrealized
            or equity_snapshot.nav != nav
            or equity_snapshot.high_water_nav != high_water
            or equity_snapshot.gross_notional != gross_notional
            or equity_snapshot.signed_units != (position.signed_units if position else ZERO)
            or equity_snapshot.time != candle.time + duration
        ):
            raise ValueError("Equity snapshot differs from independent source-mark replay")
        snapshots_replayed += 1
        final_nav = nav
        final_time = equity_snapshot.time

    if len(reconstructed_trades) != len(result.trades):
        raise ValueError("Trade summaries do not match reconstructed fill round-trips")
    for expected, trade in zip(reconstructed_trades, result.trades, strict=True):
        if any(getattr(trade, field) != value for field, value in expected.items()):
            raise ValueError(
                "Simulation trade P&L differs from reconstructed signed-fill arithmetic"
            )
        if trade.exit_reason not in {"STOP_LOSS", "STRATEGY_EXIT"}:
            raise ValueError("Trade summary has an unknown exit reason")

    open_position = result.open_position
    if (position is None) != (open_position is None):
        raise ValueError("Terminal position does not match reconstructed fill events")
    if position is not None and open_position is not None:
        if final_time is None or final_time != open_position.mark_time:
            raise ValueError("Open-position mark time does not match the final source snapshot")
        terminal_snapshot = snapshots_by_open_time.get(open_position.mark_time - duration)
        if terminal_snapshot is None or terminal_snapshot.time != open_position.mark_time:
            raise ValueError("Open-position summary has no independently checked terminal snapshot")
        if (
            open_position.signed_units != position.signed_units
            or open_position.entry_time != position.entry_time
            or open_position.entry_price != position.entry_price
            or open_position.stop_price != position.stop_price
            or open_position.entry_commission != position.entry_commission
            or open_position.financing_paid != position.financing
            or open_position.unrealized_pnl != terminal_snapshot.unrealized_pnl
        ):
            raise ValueError("Terminal open-position summary differs from event replay")

    expected_nav = final_nav if result.equity_curve else cash
    if final_time != result.ending_nav_time:
        raise ValueError("Ending NAV timestamp differs from the last independently checked mark")
    terminal_conversion_time = result.ending_nav_time or batch.candles[0].time
    if result.quote_to_account_rate != _expected_conversion_rate(costs, terminal_conversion_time):
        raise ValueError("Terminal summary conversion differs from its as-of source rate")
    if result.termination_reason == "insolvent":
        if final_nav > ZERO or not result.equity_curve or result.equity_curve[-1].nav != final_nav:
            raise ValueError("Insolvency termination lacks a loss-making terminal mark")
    elif result.termination_reason != "completed" or final_nav <= ZERO:
        raise ValueError("Simulation termination status conflicts with terminal NAV")

    expected_spread = (
        sum((value for value in spread_values if value is not None), ZERO)
        if all(value is not None for value in spread_values)
        else None
    )
    differences = {
        "balance": cash - result.ending_balance,
        "nav": expected_nav - result.ending_nav,
        "gross": expected_gross - result.gross_realized_pnl,
        "commission": expected_commission - result.commission_total,
        "financing": expected_financing - result.financing_total,
        "slippage": expected_slippage - result.slippage_cost_total,
        "gap_stress": expected_gap_stress - result.gap_stress_cost_total,
    }
    spread_difference = (
        expected_spread - result.spread_cost_total
        if expected_spread is not None and result.spread_cost_total is not None
        else None
    )
    if any(value != ZERO for value in differences.values()) or (
        (expected_spread is None) != (result.spread_cost_total is None)
        or (spread_difference is not None and spread_difference != ZERO)
    ):
        raise ValueError(f"Simulation accounting reconciliation failed: {differences}")
    return AccountingReconciliation(
        expected_ending_balance=cash,
        reported_ending_balance=result.ending_balance,
        balance_difference=differences["balance"],
        expected_ending_nav=expected_nav,
        reported_ending_nav=result.ending_nav,
        nav_difference=differences["nav"],
        gross_pnl_difference=differences["gross"],
        commission_difference=differences["commission"],
        financing_difference=differences["financing"],
        slippage_difference=differences["slippage"],
        gap_stress_difference=differences["gap_stress"],
        spread_estimate_difference=spread_difference,
        fills_replayed=len(result.fills),
        trades_replayed=len(reconstructed_trades),
        snapshots_replayed=snapshots_replayed,
        passed=True,
    )


def _expected_conversion_rate(costs: SimulationCosts, at: datetime) -> Decimal:
    instant = at.astimezone(UTC)
    if not costs.conversion_observations:
        if costs.quote_to_account_rate is None:
            raise ValueError("Independent accounting requires a conversion source")
        return costs.quote_to_account_rate
    eligible = [
        observation
        for observation in costs.conversion_observations
        if observation.effective_at <= instant and observation.published_at <= instant
    ]
    if not eligible:
        raise ValueError("Independent accounting found no as-of conversion observation")
    observation = eligible[-1]
    if (instant - observation.effective_at).total_seconds() > costs.maximum_conversion_age_seconds:
        raise ValueError("Independent accounting found a stale conversion observation")
    return observation.rate


def _replay_financing_amount(
    event: SimulatedFinancingEvent,
    costs: SimulationCosts,
    signed_units: Decimal,
) -> Decimal:
    if event.per_unit_cost_account is not None:
        if (
            costs.financing_schedule
            or event.source_id != "per_bar_proxy"
            or event.per_unit_cost_account != costs.financing_per_unit_per_bar
            or event.per_unit_cost_quote is not None
            or event.conversion_rate is not None
            or event.multiplier != Decimal("1")
        ):
            raise ValueError("Per-bar financing event differs from the fixed proxy assumption")
        return abs(signed_units) * costs.financing_per_unit_per_bar
    schedule = next(
        (
            item
            for item in costs.financing_schedule
            if item.effective_at == event.time and item.source_id == event.source_id
        ),
        None,
    )
    if schedule is None:
        raise ValueError("Financing event has no matching immutable schedule entry")
    expected_rate = (
        schedule.long_cost_per_unit_quote
        if signed_units > ZERO
        else schedule.short_cost_per_unit_quote
    )
    conversion = _expected_conversion_rate(costs, event.time)
    multiplier = costs.conversion_stress_factor if expected_rate > ZERO else Decimal("1")
    if (
        event.per_unit_cost_quote != expected_rate
        or event.per_unit_cost_account is not None
        or event.multiplier != schedule.multiplier
        or event.conversion_rate != conversion
    ):
        raise ValueError("Financing event inputs differ from the dated schedule")
    return abs(signed_units) * expected_rate * schedule.multiplier * conversion * multiplier
