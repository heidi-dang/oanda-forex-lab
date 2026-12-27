from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from backend.backtesting.exports import export_backtest_report
from backend.backtesting.metrics import _block_bootstrap_mean_ci, calculate_metrics
from backend.backtesting.runner import (
    BacktestRequest,
    ScenarioDefinition,
    _scaled_costs,
    _spread_stressed_batch,
    run_backtest,
)
from backend.backtesting.splits import (
    build_chronological_splits,
    build_walk_forward_windows,
)
from backend.domain.instruments import InstrumentSpec
from backend.domain.signals import PortfolioView, Signal
from backend.market_data.schemas import Candle, CandleBatch, CandlePrice
from backend.risk.engine import RiskPolicy
from backend.simulation.engine import (
    SimulatedTrade,
    SimulationConfig,
    SimulationCosts,
    run_simulation,
)
from backend.strategies.baselines import NoTradeStrategy

START = datetime(2026, 1, 5, tzinfo=UTC)


def make_batch(count: int = 120) -> CandleBatch:
    candles: list[Candle] = []
    for index in range(count):
        mid_open = Decimal("1.10000") + Decimal(index % 8) * Decimal("0.00005")
        mid_close = mid_open + (Decimal("0.00005") if index % 2 == 0 else Decimal("-0.00005"))
        bid_open = mid_open - Decimal("0.00010")
        bid_close = mid_close - Decimal("0.00010")
        ask_open = mid_open + Decimal("0.00010")
        ask_close = mid_close + Decimal("0.00010")
        candles.append(
            Candle(
                time=START + timedelta(minutes=15 * index),
                bid=CandlePrice(
                    o=bid_open,
                    h=max(bid_open, bid_close) + Decimal("0.00020"),
                    l=min(bid_open, bid_close) - Decimal("0.00020"),
                    c=bid_close,
                ),
                ask=CandlePrice(
                    o=ask_open,
                    h=max(ask_open, ask_close) + Decimal("0.00020"),
                    l=min(ask_open, ask_close) - Decimal("0.00020"),
                    c=ask_close,
                ),
                mid=CandlePrice(
                    o=mid_open,
                    h=max(mid_open, mid_close) + Decimal("0.00020"),
                    l=min(mid_open, mid_close) - Decimal("0.00020"),
                    c=mid_close,
                ),
                volume=100,
                complete=True,
            )
        )
    return CandleBatch.build(
        instrument="EUR_USD",
        granularity="M15",
        source="synthetic_fixture",
        candles=tuple(candles),
    )


def make_spec() -> InstrumentSpec:
    return InstrumentSpec.model_validate(
        {
            "name": "EUR_USD",
            "type": "CURRENCY",
            "displayName": "EUR/USD",
            "pipLocation": -4,
            "displayPrecision": 5,
            "tradeUnitsPrecision": 0,
            "minimumTradeSize": "1",
            "marginRate": "0.05",
        }
    )


def make_costs() -> SimulationCosts:
    return SimulationCosts(
        account_currency="USD",
        quote_to_account_rate=Decimal("1"),
        commission_per_unit=Decimal("0.00005"),
        slippage_price=Decimal("0.00001"),
        financing_per_unit_per_bar=Decimal("0.0000001"),
        assumption_label="Synthetic test costs; not broker or market observations.",
    )


def make_request(**updates: object) -> BacktestRequest:
    values: dict[str, object] = {
        "starting_balance": Decimal("10000"),
        "risk_policy": RiskPolicy(
            max_gross_notional_fraction=Decimal("0.12"),
            max_spread_by_instrument={"EUR_USD": Decimal("0.0003")},
        ),
        "gap_stress_price_buffer": Decimal("0.00050"),
        "minimum_evaluation_bars": 10,
    }
    values.update(updates)
    return BacktestRequest(**values)


class CycleStrategy:
    strategy_id = "SYNTHETIC_CYCLE"
    strategy_version = "1.0.0"
    parameter_hash = "b" * 64
    history_lookback = 10000

    def on_bar(
        self,
        batch: CandleBatch,
        portfolio: PortfolioView,
        *,
        as_of: datetime,
    ) -> Signal | None:
        candle = batch.candles[-1]
        index = int((candle.time - START).total_seconds() / 900)
        if portfolio.position_units == 0 and index % 6 == 0:
            return Signal(
                strategy_id=self.strategy_id,
                strategy_version=self.strategy_version,
                parameter_hash=self.parameter_hash,
                instrument=batch.instrument,
                bar_end_utc=as_of,
                side="LONG",
                reason_codes=("SYNTHETIC_CYCLE_ENTRY",),
                stop_distance=Decimal("0.002"),
            )
        if portfolio.position_units != 0 and portfolio.bars_held >= 1:
            return Signal(
                strategy_id=self.strategy_id,
                strategy_version=self.strategy_version,
                parameter_hash=self.parameter_hash,
                instrument=batch.instrument,
                bar_end_utc=as_of,
                side="FLAT",
                reason_codes=("SYNTHETIC_CYCLE_EXIT",),
            )
        return None


def test_chronological_splits_are_ordered_disjoint_and_embargoed() -> None:
    batch = make_batch()

    splits = build_chronological_splits(batch, embargo_bars=2)
    windows = (splits.train, splits.validation, splits.holdout)
    assert windows[0].evaluation_start_index == 0
    assert windows[1].evaluation_start_index == windows[1].start_index + 2
    assert windows[2].evaluation_start_index == windows[2].start_index + 2
    assert windows[0].end_index <= windows[1].evaluation_start_index
    assert windows[1].end_index <= windows[2].evaluation_start_index
    assert windows[-1].end_time == batch.candles[-1].time + timedelta(minutes=15)


def test_walk_forward_evaluation_ranges_do_not_overlap() -> None:
    windows = build_walk_forward_windows(make_batch(), window_count=3, embargo_bars=1)

    assert len(windows) == 3
    assert windows[0].training_end_index < windows[0].evaluation_start_index
    assert windows[0].evaluation_end_index <= windows[1].evaluation_start_index
    assert windows[1].evaluation_end_index <= windows[2].evaluation_start_index
    assert windows[0].training_end_index < windows[1].training_end_index


def test_chronological_split_rejects_short_or_invalid_ranges() -> None:
    with pytest.raises(ValueError, match="too few evaluation bars"):
        build_chronological_splits(make_batch(20), minimum_evaluation_bars=10)
    with pytest.raises(ValueError, match="leave a holdout"):
        build_chronological_splits(
            make_batch(),
            train_fraction=Decimal("0.8"),
            validation_fraction=Decimal("0.2"),
        )


def test_backtest_report_is_deterministic_and_holdout_is_sealed_by_default() -> None:
    arguments = (
        make_batch(),
        CycleStrategy(),
        make_spec(),
        make_costs(),
        make_request(),
    )
    first = run_backtest(*arguments)
    second = run_backtest(*arguments)

    assert first.manifest.report_id == second.manifest.report_id
    assert first.manifest.input_hash == second.manifest.input_hash
    assert first.holdout_disclosure == "sealed"
    assert first.split_reports[-1].visible is False
    assert first.split_reports[-1].sealed_data_hash is not None
    assert first.split_reports[-1].cases == ()
    assert first.split_reports[0].cases[0].scenario.name == "base"
    assert first.split_reports[0].cases[0].strategy_metrics.trade_count > 0
    assert first.split_reports[0].cases[0].strategy_metrics.sample_status == ("insufficient_sample")
    assert (
        first.split_reports[0].cases[0].strategy_metrics.bootstrap_mean_daily_return_ci_95 is None
    )
    assert first.split_reports[0].cases[0].strategy_accounting.passed is True
    assert first.split_reports[0].cases[0].no_trade_accounting.passed is True
    assert first.split_reports[0].cases[0].no_trade_metrics.trade_count == 0
    assert first.split_reports[0].cases[0].no_trade_result.fills == ()
    assert (
        "UTC bar-end date"
        in first.split_reports[0].cases[0].strategy_metrics.daily_boundary_convention
    )
    assert first.walk_forward_reports
    base_comparison = next(
        comparison
        for comparison in first.out_of_sample_comparisons
        if comparison.scenario_name == "base"
    )
    assert base_comparison.holdout_inspected is False
    assert base_comparison.holdout_net_return_fraction is None
    assert {case.scenario.name for case in first.split_reports[0].cases} == {
        "base",
        "variable_costs_1_5x",
        "variable_costs_2x",
        "spread_1_5x",
        "spread_2x",
        "adverse_conversion_1_1x",
        "adverse_gap",
        "stale_quote",
        "latency_one_bar",
    }


def test_backtest_cost_replay_reconciles_with_stressed_high_precision_conversion() -> None:
    costs = make_costs().model_copy(
        update={"quote_to_account_rate": Decimal("1.234567890123456789012345")}
    )

    report = run_backtest(
        make_batch(),
        CycleStrategy(),
        make_spec(),
        costs,
        make_request(),
    )

    visible_cases = tuple(
        case for split in report.split_reports if split.visible for case in split.cases
    )
    assert visible_cases
    assert all(case.strategy_accounting.passed for case in visible_cases)
    assert all(case.no_trade_accounting.passed for case in visible_cases)


def test_holdout_suffix_changes_do_not_change_visible_results_or_exports() -> None:
    original = make_batch(300)
    cutoff = build_chronological_splits(original).holdout.start_index
    shift = Decimal("0.25")

    def shift_component(component: CandlePrice | None) -> CandlePrice | None:
        if component is None:
            return None
        return component.model_copy(
            update={
                "open": component.open + shift,
                "high": component.high + shift,
                "low": component.low + shift,
                "close": component.close + shift,
            }
        )

    altered_suffix = tuple(
        candle.model_copy(
            update={
                "bid": shift_component(candle.bid),
                "ask": shift_component(candle.ask),
                "mid": shift_component(candle.mid),
            }
        )
        for candle in original.candles[cutoff:]
    )
    altered = CandleBatch.build(
        instrument=original.instrument,
        granularity=original.granularity,
        source=original.source,
        candles=original.candles[:cutoff] + altered_suffix,
        calendar=original.market_calendar,
    )

    def scale_component(component: CandlePrice | None) -> CandlePrice | None:
        if component is None:
            return None
        return component.model_copy(
            update={
                "open": component.open * Decimal("0.0001"),
                "high": component.high * Decimal("0.0001"),
                "low": component.low * Decimal("0.0001"),
                "close": component.close * Decimal("0.0001"),
            }
        )

    low_price_suffix = tuple(
        candle.model_copy(
            update={
                "bid": scale_component(candle.bid),
                "ask": scale_component(candle.ask),
                "mid": scale_component(candle.mid),
            }
        )
        for candle in original.candles[cutoff:]
    )
    low_price_holdout = CandleBatch.build(
        instrument=original.instrument,
        granularity=original.granularity,
        source=original.source,
        candles=original.candles[:cutoff] + low_price_suffix,
        calendar=original.market_calendar,
    )

    first = run_backtest(original, CycleStrategy(), make_spec(), make_costs(), make_request())
    second = run_backtest(altered, CycleStrategy(), make_spec(), make_costs(), make_request())
    third = run_backtest(
        low_price_holdout,
        CycleStrategy(),
        make_spec(),
        make_costs(),
        make_request(),
    )
    first_exports = export_backtest_report(first)
    second_exports = export_backtest_report(second)

    def exclude_sealed_metadata(value):
        if isinstance(value, dict):
            return {
                key: exclude_sealed_metadata(item)
                for key, item in value.items()
                if key not in {"dataset_hash", "sealed_data_hash"}
            }
        if isinstance(value, list):
            return [exclude_sealed_metadata(item) for item in value]
        return value

    def visible_signature(report):
        return (
            tuple(
                (
                    split.window.model_dump(mode="json"),
                    tuple(
                        exclude_sealed_metadata(case.model_dump(mode="json"))
                        for case in split.cases
                    ),
                )
                for split in report.split_reports
                if split.visible
            ),
            exclude_sealed_metadata(
                [window.model_dump(mode="json") for window in report.walk_forward_reports]
            ),
            exclude_sealed_metadata(
                [item.model_dump(mode="json") for item in report.out_of_sample_comparisons]
            ),
        )

    assert original.dataset_hash != altered.dataset_hash
    assert first.split_reports[-1].sealed_data_hash != second.split_reports[-1].sealed_data_hash
    assert visible_signature(first) == visible_signature(second)
    assert visible_signature(first) == visible_signature(third)
    assert first_exports.metrics_csv == second_exports.metrics_csv
    assert first_exports.trades_csv == second_exports.trades_csv
    assert first_exports.equity_curve_csv == second_exports.equity_curve_csv
    assert first_exports.rejections_csv == second_exports.rejections_csv


def test_backtest_payload_cannot_request_holdout_inspection() -> None:
    for field, value in (
        ("inspect_holdout", True),
        ("known_trial_count", 100000),
        ("code_revision", "a" * 40),
    ):
        with pytest.raises(ValidationError):
            make_request(**{field: value})

    report = run_backtest(
        make_batch(),
        CycleStrategy(),
        make_spec(),
        make_costs(),
        make_request(),
    )
    exported = export_backtest_report(report)

    assert report.holdout_disclosure == "sealed"
    assert report.split_reports[-1].visible is False
    assert report.split_reports[-1].cases == ()
    assert report.manifest.holdout_inspected is False
    assert report.manifest.known_trial_count is None
    assert all(
        item.holdout_net_return_fraction is None for item in report.out_of_sample_comparisons
    )
    assert report.manifest.dataset_source == "synthetic_fixture"
    assert report.manifest.limitations
    assert "split,scenario,baseline" in exported.metrics_csv
    assert "instrument,strategy_id,strategy_version" in exported.trades_csv
    assert report.manifest.report_id in exported.manifest_json


def test_stale_quote_stress_blocks_entries_and_no_trade_costs_remain_zero() -> None:
    report = run_backtest(
        make_batch(),
        CycleStrategy(),
        make_spec(),
        make_costs(),
        make_request(),
    )
    train = report.split_reports[0]
    stale = next(case for case in train.cases if case.scenario.name == "stale_quote")

    assert stale.strategy_result.fills == ()
    assert any(
        "STALE_QUOTE" in rejection.reason_codes
        for rejection in stale.strategy_result.rejected_signals
    )
    assert stale.no_trade_result.commission_total == 0
    assert stale.no_trade_result.slippage_cost_total == 0
    assert stale.no_trade_result.financing_total == 0


def test_spread_stress_rebuilds_bid_ask_around_the_unchanged_mid() -> None:
    tick = Decimal("0.00001")
    mid = CandlePrice(
        o=Decimal("1.10000"),
        h=Decimal("1.10003"),
        l=Decimal("1.09997"),
        c=Decimal("1.10000"),
    )
    bid = CandlePrice(
        o=Decimal("1.09999"),
        h=Decimal("1.10002"),
        l=Decimal("1.09996"),
        c=Decimal("1.09999"),
    )
    ask = CandlePrice(
        o=Decimal("1.10001"),
        h=Decimal("1.10004"),
        l=Decimal("1.09998"),
        c=Decimal("1.10001"),
    )
    base = CandleBatch.build(
        instrument="EUR_USD",
        granularity="M15",
        source="synthetic_fixture",
        candles=tuple(
            Candle(
                time=START + timedelta(minutes=15 * index),
                bid=bid,
                ask=ask,
                mid=mid,
                volume=100,
                complete=True,
            )
            for index in range(30)
        ),
    )
    stressed = _spread_stressed_batch(
        base,
        Decimal("1.5"),
        instrument_spec=make_spec(),
        start_time=base.candles[10].time,
        end_time=base.candles[20].time,
    )
    base_bar = base.candles[10]
    stressed_bar = stressed.candles[10]
    untouched_bar = base.candles[20]
    stress_boundary_bar = stressed.candles[20]

    assert stressed_bar.mid == base_bar.mid
    assert stressed_bar.ask is not None and stressed_bar.bid is not None
    assert base_bar.ask is not None and base_bar.bid is not None
    base_open_spread = base_bar.ask.open - base_bar.bid.open
    stressed_open_spread = stressed_bar.ask.open - stressed_bar.bid.open
    assert stressed_open_spread >= base_open_spread * Decimal("1.5")
    assert stressed_bar.bid.open <= base_bar.bid.open
    assert stressed_bar.ask.open >= base_bar.ask.open
    for component in (stressed_bar.bid, stressed_bar.ask):
        assert component is not None
        assert all(
            value == value.quantize(tick)
            for value in (component.open, component.high, component.low, component.close)
        )
    assert stress_boundary_bar == untouched_bar
    assert stressed.dataset_hash != base.dataset_hash
    simulation = run_simulation(
        stressed,
        NoTradeStrategy(),
        make_spec(),
        make_costs(),
        SimulationConfig(
            starting_balance=Decimal("10000"),
            market_tradeable=True,
            maximum_holding_bars=1,
            risk_policy=RiskPolicy(max_spread_by_instrument={"EUR_USD": Decimal("0.01")}),
        ),
    )
    assert simulation.termination_reason == "completed"


def test_scenario_cost_scaling_preserves_a_max_length_assumption_label() -> None:
    label = "x" * 240
    costs = make_costs().model_copy(update={"assumption_label": label})
    scenario = ScenarioDefinition(
        name="label_limit",
        variable_cost_factor=Decimal("1.5"),
        spread_stress_factor=Decimal("1"),
        conversion_stress_factor=Decimal("1"),
        gap_stress_price_buffer=Decimal("0.00050"),
        quote_age_stress_seconds=0,
        execution_latency_bars=0,
        description="Synthetic scenario for the label-length regression.",
    )

    scaled = _scaled_costs(costs, scenario)

    assert scaled.assumption_label == label


def test_block_bootstrap_is_seeded_and_short_samples_are_inconclusive() -> None:
    values = [Decimal(index - 15) / Decimal("10000") for index in range(40)]

    assert _block_bootstrap_mean_ci(values, seed=42) == _block_bootstrap_mean_ci(
        values,
        seed=42,
    )
    assert _block_bootstrap_mean_ci(values[:29], seed=42) is None


def test_gross_and_net_profit_factors_and_trade_block_interval_are_explicit() -> None:
    source_result = run_simulation(
        make_batch(120),
        NoTradeStrategy(),
        make_spec(),
        make_costs(),
        SimulationConfig(
            starting_balance=Decimal("10000"),
            maximum_holding_bars=2,
        ),
    )
    trades = tuple(
        SimulatedTrade(
            instrument="EUR_USD",
            strategy_id="SYNTHETIC_METRICS_TEST",
            strategy_version="1.0.0",
            signed_units=Decimal("1"),
            entry_time=START + timedelta(minutes=15 * index),
            exit_time=START + timedelta(minutes=15 * (index + 1)),
            entry_price=Decimal("1.1"),
            exit_price=Decimal("1.1"),
            gross_pnl=Decimal("10") if index < 15 else Decimal("-10"),
            entry_commission=Decimal("0"),
            exit_commission=Decimal("0"),
            financing=Decimal("0"),
            net_pnl=Decimal("5") if index < 15 else Decimal("-10"),
            exit_reason="STRATEGY_EXIT",
        )
        for index in range(30)
    )
    result = source_result.model_copy(update={"trades": trades})
    metrics = calculate_metrics(result, make_costs(), bootstrap_seed=17, known_trial_count=None)
    repeated = calculate_metrics(
        result,
        make_costs(),
        bootstrap_seed=17,
        known_trial_count=None,
    )

    assert metrics.gross_profit_factor == Decimal("1")
    assert metrics.net_profit_factor == Decimal("0.5")
    assert metrics.bootstrap_closed_trade_count == 30
    assert metrics.bootstrap_mean_net_trade_pnl_ci_95 is not None
    assert metrics.bootstrap_mean_net_trade_pnl_ci_95 == (
        repeated.bootstrap_mean_net_trade_pnl_ci_95
    )
    assert metrics.bootstrap_trade_replicates == 1000
    assert metrics.trade_uncertainty_status == "estimated"
    assert [item.day_utc for item in metrics.daily_returns] == [
        date(2026, 1, 5),
        date(2026, 1, 6),
    ]
    assert metrics.daily_returns[0].start_nav == Decimal("10000")
    assert metrics.daily_returns[1].start_nav == metrics.daily_returns[0].end_nav
    assert metrics.daily_returns[-1].end_nav == source_result.ending_nav

    short_sample = calculate_metrics(
        source_result.model_copy(update={"trades": trades[:29]}),
        make_costs(),
        bootstrap_seed=17,
        known_trial_count=None,
    )
    assert short_sample.bootstrap_closed_trade_count == 29
    assert short_sample.bootstrap_mean_net_trade_pnl_ci_95 is None
    assert short_sample.trade_uncertainty_status == "inconclusive"


def test_backtest_rejects_missing_spread_limit_or_unaligned_gap_buffer() -> None:
    request = make_request(risk_policy=RiskPolicy(max_gross_notional_fraction=Decimal("0.12")))
    with pytest.raises(ValueError, match="spread limit"):
        run_backtest(make_batch(), CycleStrategy(), make_spec(), make_costs(), request)
    with pytest.raises(ValidationError):
        make_request(
            gap_stress_price_buffer=Decimal("-0.00050"),
            risk_policy=RiskPolicy(
                max_gross_notional_fraction=Decimal("0.12"),
                max_spread_by_instrument={"EUR_USD": Decimal("0.0003")},
            ),
        )
    with pytest.raises(ValueError, match="display precision"):
        run_backtest(
            make_batch(),
            CycleStrategy(),
            make_spec(),
            make_costs(),
            make_request(
                gap_stress_price_buffer=Decimal("0.000501"),
            ),
        )
