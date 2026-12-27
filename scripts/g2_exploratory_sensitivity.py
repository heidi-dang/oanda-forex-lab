"""Run non-acceptance H1 strategy/cost sensitivity checks on private data.

This script performs only GET requests for Practice account metadata. It reads
the private development database, runs the fixed baseline strategy defaults
through the existing chronological backtest runner, and emits redacted booleans
only. It does not inspect or release holdout results, persist a research report,
or submit broker orders.
"""

from __future__ import annotations

import argparse
import json
from bisect import bisect_right
from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy.orm import Session

from backend.backtesting.runner import BacktestReport, BacktestRequest, run_backtest
from backend.backtesting.splits import build_chronological_splits
from backend.brokers.oanda_read_only import PracticeReadOnlyClient
from backend.core.config import Settings
from backend.domain.instruments import InstrumentSpec
from backend.market_data.schemas import CandleBatch
from backend.risk.engine import RiskPolicy
from backend.simulation.engine import ConversionObservation, SimulationCosts
from backend.storage.database import create_database_engine
from backend.strategies.baselines import (
    DonchianBreakoutStrategy,
    DonchianParams,
    EmaCrossParams,
    EmaCrossStrategy,
    RsiRevertParams,
    RsiRevertStrategy,
    Strategy,
)
from scripts.g1_cost_ledger_audit import (
    COMMISSION_PER_UNIT_AUD,
    RESEARCH_INSTRUMENTS,
    _load_private_batches,
)

ZERO = Decimal("0")
ONE = Decimal("1")
H1 = timedelta(hours=1)
MAX_CONVERSION_AGE_SECONDS = 604800
STARTING_BALANCE = Decimal("100000")
STRATEGY_FACTORIES: dict[str, Callable[[], Strategy]] = {
    "EMA_CROSS": lambda: EmaCrossStrategy(EmaCrossParams()),
    "RSI_REVERT": lambda: RsiRevertStrategy(RsiRevertParams()),
    "DONCHIAN": lambda: DonchianBreakoutStrategy(DonchianParams()),
}


def _source_index(batch: CandleBatch, *, close: bool) -> tuple[list[datetime], list[Decimal]]:
    times: list[datetime] = []
    values: list[Decimal] = []
    for candle in batch.candles:
        if not candle.complete or candle.mid is None:
            continue
        times.append(candle.time + H1 if close else candle.time)
        values.append(candle.mid.close if close else candle.mid.open)
    return times, values


def _value_as_of(
    index: tuple[list[datetime], list[Decimal]],
    instant: datetime,
) -> Decimal:
    times, values = index
    position = bisect_right(times, instant) - 1
    if position < 0:
        raise ValueError("No prior conversion quote is available")
    if (instant - times[position]).total_seconds() > MAX_CONVERSION_AGE_SECONDS:
        raise ValueError("Conversion quote is stale")
    return values[position]


def _conversion_observations(
    instrument: str,
    batch: CandleBatch,
    batches: dict[str, CandleBatch],
) -> tuple[ConversionObservation, ...]:
    aud_usd_open = _source_index(batches["AUD_USD"], close=False)
    usd_jpy_open = _source_index(batches["USD_JPY"], close=False)
    aud_usd_close = _source_index(batches["AUD_USD"], close=True)
    usd_jpy_close = _source_index(batches["USD_JPY"], close=True)
    observations: list[ConversionObservation] = []
    for candle in batch.candles:
        aud_usd = _value_as_of(aud_usd_open, candle.time)
        if instrument == "USD_JPY":
            usd_jpy = _value_as_of(usd_jpy_open, candle.time)
            rate = ONE / (usd_jpy * aud_usd)
        else:
            rate = ONE / aud_usd
        observations.append(
            ConversionObservation(
                effective_at=candle.time,
                published_at=candle.time,
                rate=rate,
                source_id="prior_or_contemporaneous_h1_mid_open",
            )
        )

    terminal_time = batch.candles[-1].time + H1
    aud_usd = _value_as_of(aud_usd_close, terminal_time)
    if instrument == "USD_JPY":
        usd_jpy = _value_as_of(usd_jpy_close, terminal_time)
        terminal_rate = ONE / (usd_jpy * aud_usd)
    else:
        terminal_rate = ONE / aud_usd
    observations.append(
        ConversionObservation(
            effective_at=terminal_time,
            published_at=terminal_time,
            rate=terminal_rate,
            source_id="last_completed_h1_mid_close",
        )
    )
    return tuple(observations)


def _risk_policy(batch: CandleBatch, instrument: str, tick: Decimal) -> RiskPolicy:
    splits = build_chronological_splits(batch, minimum_evaluation_bars=100)
    training_spreads = [
        candle.ask.open - candle.bid.open
        for candle in batch.candles[: splits.train.end_index]
        if candle.bid is not None and candle.ask is not None
    ]
    if not training_spreads:
        raise ValueError("Training window has no executable spread observations")
    # This limit is derived from training data only, then held fixed for
    # validation. It is a research filter, not an account-calibrated limit.
    limit = max(training_spreads) + tick * Decimal("4")
    return RiskPolicy(max_spread_by_instrument={instrument: limit})  # type: ignore[dict-item]


def _costs(
    instrument: str,
    batch: CandleBatch,
    batches: dict[str, CandleBatch],
    spec: InstrumentSpec,
) -> SimulationCosts:
    observations = _conversion_observations(instrument, batch, batches)
    tick = Decimal("1").scaleb(-spec.display_precision)
    return SimulationCosts(
        account_currency="AUD",
        quote_to_account_rate=observations[0].rate,
        conversion_observations=observations,
        maximum_conversion_age_seconds=MAX_CONVERSION_AGE_SECONDS,
        commission_per_unit=COMMISSION_PER_UNIT_AUD,
        slippage_price=tick,
        financing_per_unit_per_bar=ZERO,
        conversion_stress_factor=ONE,
        assumption_label=(
            "Exploratory; public OANDA fee; one-tick slippage; H1 spread; financing omitted."
        ),
    )


def _run_one(
    instrument: str,
    strategy_name: str,
    batch: CandleBatch,
    all_batches: dict[str, CandleBatch],
    spec: InstrumentSpec,
) -> dict[str, bool | str]:
    costs = _costs(instrument, batch, all_batches, spec)
    tick = Decimal("1").scaleb(-spec.display_precision)
    risk_policy = _risk_policy(batch, instrument, tick)
    request = BacktestRequest(
        starting_balance=STARTING_BALANCE,
        risk_policy=risk_policy,
        train_fraction=Decimal("0.60"),
        validation_fraction=Decimal("0.20"),
        embargo_bars=1,
        minimum_evaluation_bars=100,
        walk_forward_windows=3,
        maximum_holding_bars=96,
        maximum_history_bars=2500,
        maximum_candles=100000,
        gap_stress_price_buffer=tick * Decimal("10"),
        bootstrap_seed=0,
    )
    strategy = STRATEGY_FACTORIES[strategy_name]()
    report: BacktestReport = run_backtest(batch, strategy, spec, costs, request)
    visible_splits = {item.window.name: item for item in report.split_reports if item.visible}
    training = visible_splits["train"]
    validation = visible_splits["validation"]
    at_15 = "variable_costs_1_5x"
    at_2 = "variable_costs_2x"
    training_15 = next(case for case in training.cases if case.scenario.name == at_15)
    validation_15 = next(case for case in validation.cases if case.scenario.name == at_15)
    validation_2 = next(case for case in validation.cases if case.scenario.name == at_2)
    validation_positive_expectancy = validation_15.strategy_metrics.expectancy_net_per_closed_trade
    return {
        "instrument": instrument,
        "strategy": strategy_name,
        "train_and_validation_ledger_replay_passed": all(
            case.strategy_accounting.passed and case.no_trade_accounting.passed
            for case in (*training.cases, *validation.cases)
        ),
        "validation_segment_expectancy_positive_at_1_5x": (
            validation_positive_expectancy is not None and validation_positive_expectancy > ZERO
        ),
        "validation_segment_trade_floor_met": validation_15.strategy_metrics.trade_count >= 100,
        "validation_segment_drawdown_within_cap_at_2x": (
            validation_2.strategy_metrics.maximum_drawdown_fraction
            <= risk_policy.max_drawdown_fraction
        ),
        "holdout_remained_sealed": (
            report.holdout_disclosure == "sealed" and not report.manifest.holdout_inspected
        ),
        "training_1_5x_scenario_present": training_15.scenario.name == at_15,
    }


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--instrument",
        action="append",
        choices=RESEARCH_INSTRUMENTS,
        help="Limit the run to one or more registered instruments.",
    )
    parser.add_argument(
        "--strategy",
        action="append",
        choices=tuple(STRATEGY_FACTORIES),
        help="Limit the run to one or more fixed baseline strategies.",
    )
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    instruments = args.instrument or list(RESEARCH_INSTRUMENTS)
    strategies = args.strategy or list(STRATEGY_FACTORIES)
    settings = Settings(
        execution_mode="practice",
        trading_startup_state="paused",
        broker_order_submission_enabled=False,
        practice_order_submission_approved=False,
    )
    if (
        settings.app_env != "development"
        or settings.execution_mode != "practice"
        or settings.trading_startup_state != "paused"
        or settings.broker_order_submission_enabled
        or not settings.practice_credentials_configured
    ):
        raise SystemExit("Safe development Practice configuration is required.")
    engine = create_database_engine(settings)
    if engine is None:
        raise SystemExit("Development database is unavailable.")

    try:
        with PracticeReadOnlyClient(settings) as client:
            account_currency = client.get_account_snapshot().currency
            specs = {
                spec.name: spec
                for spec in client.get_instruments()
                if spec.name in RESEARCH_INSTRUMENTS
            }
        if account_currency != "AUD" or set(specs) != set(RESEARCH_INSTRUMENTS):
            raise SystemExit(
                "Practice account currency or research instrument metadata is invalid."
            )
        with Session(engine) as session:
            all_batches: dict[str, CandleBatch] = _load_private_batches(session)

        results = [
            _run_one(
                instrument, strategy_name, all_batches[instrument], all_batches, specs[instrument]
            )
            for instrument in instruments
            for strategy_name in strategies
        ]
        all_ledgers_reconciled = all(
            result["train_and_validation_ledger_replay_passed"] for result in results
        )
        print(
            json.dumps(
                {
                    "scope": "exploratory sensitivity only; not G1/G2 acceptance",
                    "mode": "practice_read_only",
                    "broker_order_submission_enabled": False,
                    "account_specific_pricing_verified": False,
                    "financing_included": False,
                    "holdout_inspected": False,
                    "g1_passed": False,
                    "g2_passed": False,
                    "all_ledgers_reconciled": all_ledgers_reconciled,
                    "results": results,
                },
                sort_keys=True,
            )
        )
        return 0 if all_ledgers_reconciled else 1
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
