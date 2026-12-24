"""Accounting summaries and reproducible block-bootstrap uncertainty estimates."""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal
from math import ceil, floor
from random import Random
from typing import Literal

from pydantic import BaseModel, ConfigDict

from backend.simulation.engine import (
    SimulatedTrade,
    SimulationCosts,
    SimulationResult,
)

ZERO = Decimal("0")
BOOTSTRAP_BLOCK_LENGTH = 5
BOOTSTRAP_REPLICATES = 1000
MINIMUM_DAILY_OBSERVATIONS = 30
MINIMUM_CLOSED_TRADES_FOR_TRADE_CI = 30


class DailyReturn(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    day_utc: date
    start_nav: Decimal
    end_nav: Decimal
    return_fraction: Decimal | None


class RejectionCount(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    reason_code: str
    count: int


class PeriodNetPnl(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    month_utc: str
    net_pnl: Decimal
    closed_trades: int


class BacktestMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    starting_balance: Decimal
    ending_balance: Decimal
    ending_nav: Decimal
    net_pnl: Decimal
    net_return_fraction: Decimal
    realized_gross_pnl: Decimal
    realized_net_pnl: Decimal
    unrealized_pnl: Decimal
    commission_cost: Decimal
    financing_cost: Decimal
    slippage_cost: Decimal
    gap_stress_cost: Decimal
    spread_cost_estimate: Decimal | None
    spread_estimate_complete: bool
    trade_count: int
    wins: int
    losses: int
    breakeven_trades: int
    average_win_net: Decimal | None
    average_loss_net: Decimal | None
    expectancy_net_per_closed_trade: Decimal | None
    gross_profit: Decimal
    gross_loss: Decimal
    gross_profit_factor: Decimal | None
    net_profit: Decimal
    net_loss: Decimal
    net_profit_factor: Decimal | None
    maximum_drawdown: Decimal
    maximum_drawdown_fraction: Decimal
    maximum_gross_exposure: Decimal
    average_gross_exposure: Decimal
    turnover: Decimal
    rejected_signal_count: int
    rejection_counts: tuple[RejectionCount, ...]
    data_gap_count: int
    scheduled_closure_count: int
    longest_losing_streak: int
    daily_returns: tuple[DailyReturn, ...]
    sharpe_daily_unannualized: Decimal | None
    sharpe_assumption: str
    bootstrap_mean_daily_return_ci_95: tuple[Decimal, Decimal] | None
    bootstrap_block_length: int
    bootstrap_replicates: int
    bootstrap_seed: int
    uncertainty_status: Literal["estimated", "inconclusive"]
    bootstrap_mean_net_trade_pnl_ci_95: tuple[Decimal, Decimal] | None
    bootstrap_closed_trade_count: int
    bootstrap_trade_block_length: int
    bootstrap_trade_replicates: int
    bootstrap_trade_seed: int
    trade_uncertainty_status: Literal["estimated", "inconclusive"]
    daily_boundary_convention: str
    monthly_net_pnl: tuple[PeriodNetPnl, ...]
    sample_status: Literal["sufficient_for_summary", "insufficient_sample"]
    multiple_testing_note: str


def calculate_metrics(
    result: SimulationResult,
    costs: SimulationCosts,
    *,
    bootstrap_seed: int,
    known_trial_count: int | None,
) -> BacktestMetrics:
    if known_trial_count is not None and known_trial_count < 1:
        raise ValueError("Known trial count must be positive")
    trades = result.trades
    net_values = [trade.net_pnl for trade in trades]
    gross_values = [trade.gross_pnl for trade in trades]
    wins = [value for value in net_values if value > ZERO]
    losses = [value for value in net_values if value < ZERO]
    gross_profit = sum((value for value in gross_values if value > ZERO), ZERO)
    gross_loss = abs(sum((value for value in gross_values if value < ZERO), ZERO))
    gross_profit_factor = gross_profit / gross_loss if gross_loss > ZERO else None
    net_profit = sum((value for value in net_values if value > ZERO), ZERO)
    net_loss = abs(sum((value for value in net_values if value < ZERO), ZERO))
    net_profit_factor = net_profit / net_loss if net_loss > ZERO else None
    realized_net = sum(net_values, ZERO)
    unrealized = result.ending_nav - result.ending_balance
    net_pnl = result.ending_nav - result.starting_balance

    maximum_drawdown = ZERO
    maximum_drawdown_fraction = ZERO
    high_water = result.starting_balance
    for snapshot in result.equity_curve:
        high_water = max(high_water, snapshot.nav)
        drawdown = max(high_water - snapshot.nav, ZERO)
        maximum_drawdown = max(maximum_drawdown, drawdown)
        if high_water > ZERO:
            maximum_drawdown_fraction = max(
                maximum_drawdown_fraction,
                drawdown / high_water,
            )

    daily_returns = _daily_returns(result)
    daily_values = [
        item.return_fraction for item in daily_returns if item.return_fraction is not None
    ]
    nonzero_daily_values = [value for value in daily_values if value != ZERO]
    sharpe = _daily_sharpe(daily_values) if len(nonzero_daily_values) >= 30 else None
    bootstrap_interval = _block_bootstrap_mean_ci(daily_values, seed=bootstrap_seed)
    bootstrap_trade_seed = bootstrap_seed ^ 0x5A17C3
    trade_values = [trade.net_pnl for trade in sorted(trades, key=lambda item: item.exit_time)]
    bootstrap_trade_interval = _block_bootstrap_mean_ci(
        trade_values,
        seed=bootstrap_trade_seed,
        minimum_observations=MINIMUM_CLOSED_TRADES_FOR_TRADE_CI,
    )

    rejection_counts: dict[str, int] = defaultdict(int)
    for rejection in result.rejected_signals:
        for code in rejection.reason_codes:
            rejection_counts[code] += 1

    monthly: dict[str, list[SimulatedTrade]] = defaultdict(list)
    for trade in trades:
        monthly[trade.exit_time.strftime("%Y-%m")].append(trade)
    monthly_net_pnl = tuple(
        PeriodNetPnl(
            month_utc=month,
            net_pnl=sum((trade.net_pnl for trade in grouped), ZERO),
            closed_trades=len(grouped),
        )
        for month, grouped in sorted(monthly.items())
    )
    turnover = sum(
        (
            abs(fill.signed_units)
            * fill.price
            * fill.quote_to_account_rate
            * fill.conversion_stress_factor
            for fill in result.fills
        ),
        ZERO,
    )
    exposures = [snapshot.gross_notional for snapshot in result.equity_curve]

    return BacktestMetrics(
        starting_balance=result.starting_balance,
        ending_balance=result.ending_balance,
        ending_nav=result.ending_nav,
        net_pnl=net_pnl,
        net_return_fraction=net_pnl / result.starting_balance,
        realized_gross_pnl=result.gross_realized_pnl,
        realized_net_pnl=realized_net,
        unrealized_pnl=unrealized,
        commission_cost=result.commission_total,
        financing_cost=result.financing_total,
        slippage_cost=result.slippage_cost_total,
        gap_stress_cost=result.gap_stress_cost_total,
        spread_cost_estimate=result.spread_cost_total,
        spread_estimate_complete=result.spread_cost_total is not None,
        trade_count=len(trades),
        wins=len(wins),
        losses=len(losses),
        breakeven_trades=sum(value == ZERO for value in net_values),
        average_win_net=sum(wins, ZERO) / len(wins) if wins else None,
        average_loss_net=sum(losses, ZERO) / len(losses) if losses else None,
        expectancy_net_per_closed_trade=(realized_net / len(trades) if trades else None),
        gross_profit=gross_profit,
        gross_loss=gross_loss,
        gross_profit_factor=gross_profit_factor,
        net_profit=net_profit,
        net_loss=net_loss,
        net_profit_factor=net_profit_factor,
        maximum_drawdown=maximum_drawdown,
        maximum_drawdown_fraction=maximum_drawdown_fraction,
        maximum_gross_exposure=max(exposures, default=ZERO),
        average_gross_exposure=(sum(exposures, ZERO) / len(exposures) if exposures else ZERO),
        turnover=turnover,
        rejected_signal_count=len(result.rejected_signals),
        rejection_counts=tuple(
            RejectionCount(reason_code=code, count=count)
            for code, count in sorted(rejection_counts.items())
        ),
        data_gap_count=result.data_gap_count,
        scheduled_closure_count=result.scheduled_closure_count,
        longest_losing_streak=_longest_losing_streak(trades),
        daily_returns=tuple(daily_returns),
        sharpe_daily_unannualized=sharpe,
        sharpe_assumption=(
            "Unannualized daily Sharpe; zero risk-free return; UTC day-close NAV; "
            "not shown unless at least 30 nonzero daily returns exist."
        ),
        bootstrap_mean_daily_return_ci_95=bootstrap_interval,
        bootstrap_block_length=BOOTSTRAP_BLOCK_LENGTH,
        bootstrap_replicates=(BOOTSTRAP_REPLICATES if bootstrap_interval is not None else 0),
        bootstrap_seed=bootstrap_seed,
        uncertainty_status="estimated" if bootstrap_interval is not None else "inconclusive",
        bootstrap_mean_net_trade_pnl_ci_95=bootstrap_trade_interval,
        bootstrap_closed_trade_count=len(trade_values),
        bootstrap_trade_block_length=BOOTSTRAP_BLOCK_LENGTH,
        bootstrap_trade_replicates=(
            BOOTSTRAP_REPLICATES if bootstrap_trade_interval is not None else 0
        ),
        bootstrap_trade_seed=bootstrap_trade_seed,
        trade_uncertainty_status=(
            "estimated" if bootstrap_trade_interval is not None else "inconclusive"
        ),
        daily_boundary_convention=(
            "Group each equity snapshot by its UTC bar-end date and use that date's "
            "last snapshot. The first partial day is measured from starting balance; "
            "missing dates are omitted; the final partial day ends at its last observed bar."
        ),
        monthly_net_pnl=monthly_net_pnl,
        sample_status=(
            "sufficient_for_summary"
            if len(trades) >= 30 and len(daily_values) >= MINIMUM_DAILY_OBSERVATIONS
            else "insufficient_sample"
        ),
        multiple_testing_note=(
            (
                f"Persisted experiment trial count: {known_trial_count}; "
                "no multiple-testing correction is applied."
            )
            if known_trial_count is not None
            else (
                "Known trial count is unavailable for this unregistered run; "
                "no multiple-testing correction is applied."
            )
        ),
    )


def _daily_returns(result: SimulationResult) -> list[DailyReturn]:
    grouped: dict[date, Decimal] = {}
    for snapshot in result.equity_curve:
        grouped[snapshot.time.date()] = snapshot.nav
    returns: list[DailyReturn] = []
    previous_nav = result.starting_balance
    for day, end_nav in sorted(grouped.items()):
        return_fraction = end_nav / previous_nav - Decimal("1") if previous_nav > ZERO else None
        returns.append(
            DailyReturn(
                day_utc=day,
                start_nav=previous_nav,
                end_nav=end_nav,
                return_fraction=return_fraction,
            )
        )
        previous_nav = end_nav
    return returns


def _daily_sharpe(values: list[Decimal]) -> Decimal | None:
    if len(values) < 2:
        return None
    mean = sum(values, ZERO) / len(values)
    variance = sum(((value - mean) ** 2 for value in values), ZERO) / len(values)
    standard_deviation = variance.sqrt()
    return mean / standard_deviation if standard_deviation > ZERO else None


def _block_bootstrap_mean_ci(
    values: list[Decimal],
    *,
    seed: int,
    minimum_observations: int = MINIMUM_DAILY_OBSERVATIONS,
) -> tuple[Decimal, Decimal] | None:
    if len(values) < minimum_observations:
        return None
    generator = Random(seed)
    block_length = min(BOOTSTRAP_BLOCK_LENGTH, len(values))
    means: list[Decimal] = []
    for _ in range(BOOTSTRAP_REPLICATES):
        sample: list[Decimal] = []
        while len(sample) < len(values):
            start = generator.randrange(len(values))
            sample.extend(values[(start + offset) % len(values)] for offset in range(block_length))
        sample = sample[: len(values)]
        means.append(sum(sample, ZERO) / len(sample))
    means.sort()
    lower_index = floor(Decimal("0.025") * (len(means) - 1))
    upper_index = ceil(Decimal("0.975") * (len(means) - 1))
    return means[lower_index], means[upper_index]


def _longest_losing_streak(trades: tuple[SimulatedTrade, ...]) -> int:
    longest = current = 0
    for trade in sorted(trades, key=lambda item: item.exit_time):
        if trade.net_pnl < ZERO:
            current += 1
            longest = max(longest, current)
        else:
            current = 0
    return longest
