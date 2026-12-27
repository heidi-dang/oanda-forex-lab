"""Offline deterministic backtest orchestration; no broker clients are imported."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from datetime import datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from hashlib import sha256
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.backtesting.accounting import (
    AccountingReconciliation,
    reconcile_simulation_accounting,
)
from backend.backtesting.metrics import BacktestMetrics, calculate_metrics
from backend.backtesting.splits import (
    ChronologicalSplits,
    EvaluationWindow,
    WalkForwardWindow,
    build_chronological_splits,
    build_walk_forward_windows,
)
from backend.domain.instruments import InstrumentSpec
from backend.market_data.schemas import CandleBatch, CandlePrice
from backend.risk.engine import RiskPolicy
from backend.simulation.engine import (
    SimulationConfig,
    SimulationCosts,
    SimulationResult,
    run_simulation,
)
from backend.strategies.baselines import TIMEFRAME_DURATION, NoTradeStrategy, Strategy

ZERO = Decimal("0")
ONE = Decimal("1")
SUPPORTED_COST_FACTORS = (
    ("base", ONE),
    ("variable_costs_1_5x", Decimal("1.5")),
    ("variable_costs_2x", Decimal("2")),
)
MAXIMUM_CANDLES = 100000


class BacktestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    starting_balance: Decimal = Field(gt=ZERO)
    risk_policy: RiskPolicy = Field(default_factory=RiskPolicy)
    train_fraction: Decimal = Field(default=Decimal("0.60"), gt=ZERO, lt=ONE)
    validation_fraction: Decimal = Field(default=Decimal("0.20"), gt=ZERO, lt=ONE)
    embargo_bars: int = Field(default=1, ge=0, le=100)
    minimum_evaluation_bars: int = Field(default=10, ge=2, le=10000)
    walk_forward_windows: int = Field(default=3, ge=2, le=10)
    maximum_holding_bars: int = Field(default=96, ge=1, le=10000)
    maximum_history_bars: int = Field(default=2500, ge=1, le=10000)
    maximum_candles: int = Field(default=5000, ge=100, le=MAXIMUM_CANDLES)
    gap_stress_price_buffer: Decimal = Field(gt=ZERO)
    bootstrap_seed: int = Field(default=0, ge=0, le=2**31 - 1)


class ScenarioDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    variable_cost_factor: Decimal = Field(ge=ONE, le=Decimal("2"))
    spread_stress_factor: Decimal = Field(ge=ONE, le=Decimal("2"))
    conversion_stress_factor: Decimal = Field(ge=ONE, le=Decimal("2"))
    gap_stress_price_buffer: Decimal = Field(ge=ZERO)
    quote_age_stress_seconds: int = Field(ge=0, le=86400)
    execution_latency_bars: int = Field(ge=0, le=10)
    description: str = Field(min_length=12, max_length=240)


class BacktestCase(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    scenario: ScenarioDefinition
    strategy_result: SimulationResult
    strategy_accounting: AccountingReconciliation
    strategy_metrics: BacktestMetrics
    no_trade_result: SimulationResult
    no_trade_accounting: AccountingReconciliation
    no_trade_metrics: BacktestMetrics


class SplitReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    window: EvaluationWindow
    visible: bool
    sealed_data_hash: str | None
    cases: tuple[BacktestCase, ...]


class WalkForwardReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    window: WalkForwardWindow
    strategy_result: SimulationResult
    strategy_metrics: BacktestMetrics
    no_trade_result: SimulationResult
    no_trade_metrics: BacktestMetrics


class OutOfSampleComparison(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    scenario_name: str
    training_net_return_fraction: Decimal
    validation_net_return_fraction: Decimal
    validation_return_minus_training: Decimal
    training_net_expectancy: Decimal | None
    validation_net_expectancy: Decimal | None
    validation_expectancy_minus_training: Decimal | None
    holdout_net_return_fraction: Decimal | None
    holdout_inspected: bool


class BacktestManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    report_id: str
    input_hash: str
    dataset_hash: str
    dataset_source: str
    calendar_version: str
    calendar_definition_hash: str
    instrument: str
    granularity: str
    first_candle_time: str
    last_candle_time: str
    strategy_id: str
    strategy_version: str
    strategy_parameter_hash: str
    strategy_history_lookback_bars: int
    maximum_history_bars: int
    instrument_spec: InstrumentSpec
    risk_policy: RiskPolicy
    base_costs: SimulationCosts
    risk_policy_hash: str
    base_costs_hash: str
    chronological_windows: tuple[EvaluationWindow, ...]
    walk_forward_windows: tuple[WalkForwardWindow, ...]
    scenarios: tuple[ScenarioDefinition, ...]
    code_revision: str | None
    implementation_hash: str
    dependency_lock_hash: str
    bootstrap_seed: int
    known_trial_count: int | None
    holdout_inspected: bool
    limitations: tuple[str, ...]


class BacktestReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: Literal["historical_backtest"] = "historical_backtest"
    manifest: BacktestManifest
    chronological_splits: ChronologicalSplits
    split_reports: tuple[SplitReport, ...]
    out_of_sample_comparisons: tuple[OutOfSampleComparison, ...]
    walk_forward_reports: tuple[WalkForwardReport, ...]
    holdout_disclosure: Literal["sealed"] = "sealed"


def run_backtest(
    batch: CandleBatch,
    strategy: Strategy,
    instrument_spec: InstrumentSpec,
    costs: SimulationCosts,
    request: BacktestRequest,
    *,
    checkpoint: Callable[[], None] | None = None,
) -> BacktestReport:
    """Run frozen strategy/cost variants offline and preserve every result."""
    _validate_inputs(batch, strategy, instrument_spec, costs, request)
    splits = build_chronological_splits(
        batch,
        train_fraction=request.train_fraction,
        validation_fraction=request.validation_fraction,
        embargo_bars=request.embargo_bars,
        minimum_evaluation_bars=request.minimum_evaluation_bars,
    )
    # Evaluate walk-forward windows exclusively on the development prefix.
    # A sealed holdout must never influence any visible result, export, or trial.
    # Prefix indices remain aligned to the original batch's chronological indices.
    development_batch = CandleBatch.build(
        instrument=batch.instrument,
        granularity=batch.granularity,
        source=batch.source,
        candles=batch.candles[: splits.holdout.start_index],
        calendar=batch.market_calendar,
    )
    walk_forward_windows = build_walk_forward_windows(
        development_batch,
        initial_training_fraction=request.train_fraction,
        window_count=request.walk_forward_windows,
        embargo_bars=request.embargo_bars,
        minimum_evaluation_bars=request.minimum_evaluation_bars,
    )
    scenario_definitions = _scenario_definitions(request, costs)
    visible_splits: list[SplitReport] = []
    for split_index, window in enumerate((splits.train, splits.validation, splits.holdout)):
        visible = window.name != "holdout"
        if not visible:
            sealed_subset = _subset_hash(batch, window)
            visible_splits.append(
                SplitReport(
                    window=window,
                    visible=False,
                    sealed_data_hash=sealed_subset,
                    cases=(),
                )
            )
            continue
        cases = tuple(
            _run_case(
                batch,
                strategy,
                instrument_spec,
                costs,
                request,
                window,
                scenario,
                split_index * 10 + scenario_index,
                checkpoint=checkpoint,
            )
            for scenario_index, scenario in enumerate(scenario_definitions)
        )
        visible_splits.append(
            SplitReport(
                window=window,
                visible=True,
                sealed_data_hash=None,
                cases=cases,
            )
        )

    walk_forward_reports: list[WalkForwardReport] = []
    base_scenario = scenario_definitions[0]
    for index, walk_window in enumerate(walk_forward_windows):
        evaluation = EvaluationWindow(
            name=walk_window.name,
            start_index=walk_window.training_end_index,
            evaluation_start_index=walk_window.evaluation_start_index,
            end_index=walk_window.evaluation_end_index,
            start_time=walk_window.evaluation_start_time,
            end_time=walk_window.evaluation_end_time,
            embargo_bars=walk_window.embargo_bars,
        )
        case = _run_case(
            batch,
            strategy,
            instrument_spec,
            costs,
            request,
            evaluation,
            base_scenario,
            100 + index,
            checkpoint=checkpoint,
        )
        walk_forward_reports.append(
            WalkForwardReport(
                window=walk_window,
                strategy_result=case.strategy_result,
                strategy_metrics=case.strategy_metrics,
                no_trade_result=case.no_trade_result,
                no_trade_metrics=case.no_trade_metrics,
            )
        )

    source_fingerprint = _implementation_hash()
    lock_hash = _dependency_lock_hash()
    payload = {
        "dataset_hash": batch.dataset_hash,
        "source": batch.source,
        "instrument": batch.instrument,
        "granularity": batch.granularity,
        "price_components": batch.price_components,
        "calendar_version": batch.calendar_version,
        "calendar_definition_hash": batch.market_calendar.definition_hash,
        "instrument_spec": instrument_spec.model_dump(mode="json"),
        "strategy_id": strategy.strategy_id,
        "strategy_version": strategy.strategy_version,
        "strategy_parameter_hash": strategy.parameter_hash,
        "risk_policy_hash": request.risk_policy.policy_hash,
        "costs": costs.model_dump(mode="json"),
        "request": request.model_dump(mode="json"),
        "implementation_hash": source_fingerprint,
        "dependency_lock_hash": lock_hash,
        "splits": splits.model_dump(mode="json"),
        "scenarios": [scenario.model_dump(mode="json") for scenario in scenario_definitions],
    }
    input_hash = _hash_json(payload)
    report_id = sha256(f"forex-lab-backtest-v1:{input_hash}".encode()).hexdigest()
    manifest = BacktestManifest(
        report_id=report_id,
        input_hash=input_hash,
        dataset_hash=batch.dataset_hash,
        dataset_source=batch.source,
        calendar_version=batch.calendar_version,
        calendar_definition_hash=batch.market_calendar.definition_hash,
        instrument=batch.instrument,
        granularity=batch.granularity,
        first_candle_time=batch.candles[0].time.isoformat(),
        last_candle_time=batch.candles[-1].time.isoformat(),
        strategy_id=strategy.strategy_id,
        strategy_version=strategy.strategy_version,
        strategy_parameter_hash=strategy.parameter_hash,
        strategy_history_lookback_bars=getattr(strategy, "history_lookback", 1),
        maximum_history_bars=request.maximum_history_bars,
        instrument_spec=instrument_spec,
        risk_policy=request.risk_policy,
        base_costs=costs,
        risk_policy_hash=request.risk_policy.policy_hash,
        base_costs_hash=_hash_json(costs.model_dump(mode="json")),
        chronological_windows=(splits.train, splits.validation, splits.holdout),
        walk_forward_windows=walk_forward_windows,
        scenarios=scenario_definitions,
        code_revision=_trusted_build_revision(),
        implementation_hash=source_fingerprint,
        dependency_lock_hash=lock_hash,
        bootstrap_seed=request.bootstrap_seed,
        known_trial_count=None,
        holdout_inspected=False,
        limitations=(
            "Research-only local simulation; it does not submit broker orders.",
            "Observed bid/ask spread remains unchanged in variable-cost stress scenarios.",
            (
                "The adverse-gap scenario adds a fixed price buffer only to stops "
                "gapped through at open."
            ),
            "Stale-quote stress blocks entries using the independent risk engine.",
            "Latency stress delays eligible entry by one additional bar.",
            (
                "Intrabar stop spread attribution is unknown when OHLC data cannot "
                "identify the fill quote."
            ),
            (
                "No partial fills, liquidity cap, explicit external cash flows, "
                "or tick replay are modeled."
            ),
            (
                "Financing is a per-bar estimate; broker rollover schedules and "
                "holiday multipliers are not modeled."
            ),
            (
                "Unregistered direct runs have no authoritative experiment trial count; "
                "no multiple-testing correction is applied."
            ),
            "No naive exposure-matched benchmark is defined; no unsupported proxy is reported.",
            "Regime stability is summarized by UTC exit month; no causal regime label is inferred.",
            (
                "The holdout remains sealed in all direct backtest reports. "
                "Only the durable frozen-experiment release flow may authorize one-time access."
            ),
        ),
    )
    return BacktestReport(
        manifest=manifest,
        chronological_splits=splits,
        split_reports=tuple(visible_splits),
        out_of_sample_comparisons=_out_of_sample_comparisons(
            visible_splits,
            scenario_definitions,
            holdout_inspected=False,
        ),
        walk_forward_reports=tuple(walk_forward_reports),
        holdout_disclosure="sealed",
    )


def _out_of_sample_comparisons(
    split_reports: list[SplitReport],
    scenarios: tuple[ScenarioDefinition, ...],
    *,
    holdout_inspected: bool,
) -> tuple[OutOfSampleComparison, ...]:
    training = split_reports[0]
    validation = split_reports[1]
    holdout = split_reports[2]
    comparisons: list[OutOfSampleComparison] = []
    for scenario in scenarios:
        train_case = next(case for case in training.cases if case.scenario.name == scenario.name)
        validation_case = next(
            case for case in validation.cases if case.scenario.name == scenario.name
        )
        holdout_case = (
            next(case for case in holdout.cases if case.scenario.name == scenario.name)
            if holdout_inspected
            else None
        )
        train_expectancy = train_case.strategy_metrics.expectancy_net_per_closed_trade
        validation_expectancy = validation_case.strategy_metrics.expectancy_net_per_closed_trade
        comparisons.append(
            OutOfSampleComparison(
                scenario_name=scenario.name,
                training_net_return_fraction=train_case.strategy_metrics.net_return_fraction,
                validation_net_return_fraction=(
                    validation_case.strategy_metrics.net_return_fraction
                ),
                validation_return_minus_training=(
                    validation_case.strategy_metrics.net_return_fraction
                    - train_case.strategy_metrics.net_return_fraction
                ),
                training_net_expectancy=train_expectancy,
                validation_net_expectancy=validation_expectancy,
                validation_expectancy_minus_training=(
                    validation_expectancy - train_expectancy
                    if train_expectancy is not None and validation_expectancy is not None
                    else None
                ),
                holdout_net_return_fraction=(
                    holdout_case.strategy_metrics.net_return_fraction
                    if holdout_case is not None
                    else None
                ),
                holdout_inspected=holdout_inspected,
            )
        )
    return tuple(comparisons)


def _validate_inputs(
    batch: CandleBatch,
    strategy: Strategy,
    instrument_spec: InstrumentSpec,
    costs: SimulationCosts,
    request: BacktestRequest,
) -> None:
    if not batch.candles:
        raise ValueError("Backtests require a nonempty immutable candle batch")
    if len(batch.candles) > request.maximum_candles:
        raise ValueError("Dataset exceeds the configured maximum candle count")
    if any(
        not candle.complete or candle.bid is None or candle.ask is None or candle.mid is None
        for candle in batch.candles
    ):
        raise ValueError("Backtests require complete MBA candles; quarantine partial observations")
    if instrument_spec.name != batch.instrument:
        raise ValueError("Instrument metadata does not match the candle batch")
    if costs.quote_to_account_rate is None:
        raise ValueError("Quote-to-account conversion is required")
    if request.risk_policy.spread_limit(batch.instrument) is None:
        raise ValueError("A calibrated instrument spread limit is required for backtesting")
    if not strategy.strategy_id or not strategy.strategy_version:
        raise ValueError("Strategy identity and version are required")
    if len(strategy.parameter_hash) != 64 or any(
        char not in "0123456789abcdef" for char in strategy.parameter_hash
    ):
        raise ValueError("Strategy parameter hash must be a lowercase SHA-256 digest")
    times = [candle.time for candle in batch.candles]
    if any(current <= previous for previous, current in zip(times, times[1:], strict=False)):
        raise ValueError("Dataset candles must have strictly increasing timestamps")
    duration_seconds = int(
        {
            "M15": 15 * 60,
            "H1": 60 * 60,
        }[batch.granularity]
    )
    if any(
        candle.time.second != 0
        or candle.time.microsecond != 0
        or int(candle.time.timestamp()) % duration_seconds
        for candle in batch.candles
    ):
        raise ValueError("Dataset timestamps must align to the declared UTC granularity")
    if batch.price_components != "MBA":
        raise ValueError("Backtests require an accurately labeled complete MBA dataset")
    tick = Decimal("1").scaleb(-instrument_spec.display_precision)
    if request.gap_stress_price_buffer % tick != ZERO:
        raise ValueError("Adverse-gap buffer must align to the instrument display precision")


def _scenario_definitions(
    request: BacktestRequest,
    costs: SimulationCosts,
) -> tuple[ScenarioDefinition, ...]:
    scenarios = [
        ScenarioDefinition(
            name="base",
            variable_cost_factor=ONE,
            spread_stress_factor=ONE,
            conversion_stress_factor=ONE,
            gap_stress_price_buffer=ZERO,
            quote_age_stress_seconds=0,
            execution_latency_bars=0,
            description="Configured costs with no additional stress.",
        ),
        ScenarioDefinition(
            name="variable_costs_1_5x",
            variable_cost_factor=Decimal("1.5"),
            spread_stress_factor=ONE,
            conversion_stress_factor=ONE,
            gap_stress_price_buffer=ZERO,
            quote_age_stress_seconds=0,
            execution_latency_bars=0,
            description="Commission, slippage, and financing at 1.5x; observed spread unchanged.",
        ),
        ScenarioDefinition(
            name="variable_costs_2x",
            variable_cost_factor=Decimal("2"),
            spread_stress_factor=ONE,
            conversion_stress_factor=ONE,
            gap_stress_price_buffer=ZERO,
            quote_age_stress_seconds=0,
            execution_latency_bars=0,
            description="Commission, slippage, and financing at 2x; observed spread unchanged.",
        ),
        ScenarioDefinition(
            name="spread_1_5x",
            variable_cost_factor=ONE,
            spread_stress_factor=Decimal("1.5"),
            conversion_stress_factor=ONE,
            gap_stress_price_buffer=ZERO,
            quote_age_stress_seconds=0,
            execution_latency_bars=0,
            description="Bid/ask distance from mid widened to 1.5x; all other inputs unchanged.",
        ),
        ScenarioDefinition(
            name="spread_2x",
            variable_cost_factor=ONE,
            spread_stress_factor=Decimal("2"),
            conversion_stress_factor=ONE,
            gap_stress_price_buffer=ZERO,
            quote_age_stress_seconds=0,
            execution_latency_bars=0,
            description="Bid/ask distance from mid widened to 2x; all other inputs unchanged.",
        ),
        ScenarioDefinition(
            name="adverse_conversion_1_1x",
            variable_cost_factor=ONE,
            spread_stress_factor=ONE,
            conversion_stress_factor=Decimal("1.1"),
            gap_stress_price_buffer=ZERO,
            quote_age_stress_seconds=0,
            execution_latency_bars=0,
            description=(
                "Quote-currency losses and conversion-based costs are stressed 10%; "
                "gains are not increased."
            ),
        ),
        ScenarioDefinition(
            name="adverse_gap",
            variable_cost_factor=ONE,
            spread_stress_factor=ONE,
            conversion_stress_factor=ONE,
            gap_stress_price_buffer=request.gap_stress_price_buffer,
            quote_age_stress_seconds=0,
            execution_latency_bars=0,
            description=(
                "Adds the caller-specified adverse price buffer to opening fills "
                "that gap through an active stop."
            ),
        ),
        ScenarioDefinition(
            name="stale_quote",
            variable_cost_factor=ONE,
            spread_stress_factor=ONE,
            conversion_stress_factor=ONE,
            gap_stress_price_buffer=ZERO,
            quote_age_stress_seconds=request.risk_policy.max_quote_age_seconds + 1,
            execution_latency_bars=0,
            description="Ages observed quotes past the policy limit so risk blocks new entries.",
        ),
        ScenarioDefinition(
            name="latency_one_bar",
            variable_cost_factor=ONE,
            spread_stress_factor=ONE,
            conversion_stress_factor=ONE,
            gap_stress_price_buffer=ZERO,
            quote_age_stress_seconds=0,
            execution_latency_bars=1,
            description="Delays entry eligibility by one additional bar and rechecks risk at fill.",
        ),
    ]
    if costs.financing_per_unit_per_bar == ZERO and not costs.financing_schedule:
        scenarios[1] = scenarios[1].model_copy(
            update={
                "description": (
                    "Commission and slippage at 1.5x; financing is explicitly configured as zero; "
                    "observed spread unchanged."
                )
            }
        )
        scenarios[2] = scenarios[2].model_copy(
            update={
                "description": (
                    "Commission and slippage at 2x; financing is explicitly configured as zero; "
                    "observed spread unchanged."
                )
            }
        )
    return tuple(scenarios)


def _run_case(
    batch: CandleBatch,
    strategy: Strategy,
    instrument_spec: InstrumentSpec,
    base_costs: SimulationCosts,
    request: BacktestRequest,
    window: EvaluationWindow,
    scenario: ScenarioDefinition,
    seed_offset: int,
    *,
    checkpoint: Callable[[], None] | None = None,
) -> BacktestCase:
    costs = _scaled_costs(base_costs, scenario)
    scenario_batch = _spread_stressed_batch(
        batch,
        scenario.spread_stress_factor,
        instrument_spec=instrument_spec,
        start_time=window.start_time,
        end_time=window.end_time,
    )
    config = SimulationConfig(
        starting_balance=request.starting_balance,
        market_tradeable=True,
        maximum_history_bars=request.maximum_history_bars,
        execution_latency_bars=scenario.execution_latency_bars,
        quote_age_stress_seconds=scenario.quote_age_stress_seconds,
        gap_stress_price_buffer=scenario.gap_stress_price_buffer,
        simulation_start_time=window.start_time,
        simulation_end_time=window.end_time,
        risk_policy=request.risk_policy,
        maximum_holding_bars=request.maximum_holding_bars,
    )
    strategy_result = run_simulation(
        scenario_batch, strategy, instrument_spec, costs, config, checkpoint=checkpoint
    )
    no_trade_result = run_simulation(
        scenario_batch, NoTradeStrategy(), instrument_spec, costs, config, checkpoint=checkpoint
    )
    strategy_accounting = reconcile_simulation_accounting(
        strategy_result, scenario_batch, costs, instrument_spec
    )
    no_trade_accounting = reconcile_simulation_accounting(
        no_trade_result, scenario_batch, costs, instrument_spec
    )
    strategy_metrics = calculate_metrics(
        strategy_result,
        costs,
        bootstrap_seed=request.bootstrap_seed + seed_offset,
        known_trial_count=None,
    )
    no_trade_metrics = calculate_metrics(
        no_trade_result,
        costs,
        bootstrap_seed=request.bootstrap_seed + seed_offset,
        known_trial_count=None,
    )
    return BacktestCase(
        scenario=scenario,
        strategy_result=strategy_result,
        strategy_accounting=strategy_accounting,
        strategy_metrics=strategy_metrics,
        no_trade_result=no_trade_result,
        no_trade_accounting=no_trade_accounting,
        no_trade_metrics=no_trade_metrics,
    )


def _scaled_costs(
    base: SimulationCosts,
    scenario: ScenarioDefinition,
) -> SimulationCosts:
    factor = scenario.variable_cost_factor
    if base.conversion_stress_factor * scenario.conversion_stress_factor > Decimal("2"):
        raise ValueError("Combined conversion stress exceeds the supported limit")
    updated = base.model_dump()
    updated.update(
        {
            "commission_per_unit": base.commission_per_unit * factor,
            "slippage_price": base.slippage_price * factor,
            "financing_per_unit_per_bar": base.financing_per_unit_per_bar * factor,
            "financing_schedule": tuple(
                event.model_copy(
                    update={
                        "long_cost_per_unit_quote": (
                            max(event.long_cost_per_unit_quote, ZERO) * factor
                            + min(event.long_cost_per_unit_quote, ZERO)
                        ),
                        "short_cost_per_unit_quote": (
                            max(event.short_cost_per_unit_quote, ZERO) * factor
                            + min(event.short_cost_per_unit_quote, ZERO)
                        ),
                    }
                )
                for event in base.financing_schedule
            ),
            "conversion_stress_factor": (
                base.conversion_stress_factor * scenario.conversion_stress_factor
            ),
            # Scenario metadata is recorded on each report case; preserve the
            # user-supplied label within its fixed length limit.
            "assumption_label": base.assumption_label,
        }
    )
    return SimulationCosts.model_validate(updated)


def _spread_stressed_batch(
    batch: CandleBatch,
    factor: Decimal,
    *,
    instrument_spec: InstrumentSpec,
    start_time: datetime | None = None,
    end_time: datetime | None = None,
) -> CandleBatch:
    if instrument_spec.name != batch.instrument:
        raise ValueError("Spread stress instrument metadata does not match the candle batch")
    if factor == ONE:
        return batch
    tick = Decimal("1").scaleb(-instrument_spec.display_precision)

    def widen(
        component: CandlePrice | None,
        mid: CandlePrice | None,
        *,
        is_bid: bool,
    ) -> CandlePrice | None:
        if component is None or mid is None:
            return None
        values: dict[str, Decimal] = {}
        for field in ("open", "high", "low", "close"):
            distance = abs(getattr(component, field) - getattr(mid, field))
            widened = (
                getattr(mid, field) - distance * factor
                if is_bid
                else getattr(mid, field) + distance * factor
            )
            values[field] = widened.quantize(
                tick,
                rounding=ROUND_FLOOR if is_bid else ROUND_CEILING,
            )
        values["high"] = max(values.values())
        values["low"] = min(values.values())
        return CandlePrice.model_validate(values)

    duration = TIMEFRAME_DURATION[batch.granularity]
    candles = tuple(
        candle.model_copy(
            update={
                "bid": widen(candle.bid, candle.mid, is_bid=True),
                "ask": widen(candle.ask, candle.mid, is_bid=False),
            }
        )
        if (
            (start_time is None or candle.time + duration > start_time)
            and (end_time is None or candle.time < end_time)
        )
        else candle
        for candle in batch.candles
    )
    return CandleBatch.build(
        instrument=batch.instrument,
        granularity=batch.granularity,
        source=batch.source,
        candles=candles,
        calendar=batch.market_calendar,
    )


def _subset_hash(batch: CandleBatch, window: EvaluationWindow) -> str:
    subset = batch.candles[window.evaluation_start_index : window.end_index]
    return CandleBatch.build(
        instrument=batch.instrument,
        granularity=batch.granularity,
        source=batch.source,
        candles=subset,
        calendar=batch.market_calendar,
    ).dataset_hash


def _implementation_hash() -> str:
    root = Path(__file__).resolve().parents[2]
    source_files = (
        Path(__file__),
        root / "backend" / "backtesting" / "accounting.py",
        root / "backend" / "backtesting" / "exports.py",
        root / "backend" / "backtesting" / "metrics.py",
        root / "backend" / "backtesting" / "splits.py",
        root / "backend" / "backtesting" / "experiments.py",
        root / "backend" / "backtesting" / "service.py",
        root / "backend" / "simulation" / "engine.py",
        root / "backend" / "risk" / "engine.py",
        root / "backend" / "strategies" / "baselines.py",
        root / "backend" / "domain" / "instruments.py",
        root / "backend" / "domain" / "signals.py",
        root / "backend" / "market_data" / "calendar.py",
        root / "backend" / "market_data" / "schemas.py",
    )
    digest = sha256()
    for path in source_files:
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _dependency_lock_hash() -> str:
    lock_path = Path(__file__).resolve().parents[2] / "uv.lock"
    if not lock_path.is_file():
        raise RuntimeError("uv.lock is required to create a reproducible backtest report")
    return sha256(lock_path.read_bytes()).hexdigest()


def _trusted_build_revision() -> str | None:
    for name in ("APP_CODE_REVISION", "GIT_COMMIT_SHA"):
        value = os.environ.get(name, "").strip().lower()
        if re.fullmatch(r"[a-f0-9]{40}", value):
            return value
    return None


def _hash_json(value: object) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return sha256(encoded).hexdigest()
