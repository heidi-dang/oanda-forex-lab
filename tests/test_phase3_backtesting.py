from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from backend.backtesting.exports import export_backtest_report
from backend.backtesting.metrics import _block_bootstrap_mean_ci
from backend.backtesting.runner import BacktestRequest, run_backtest
from backend.backtesting.splits import (
    build_chronological_splits,
    build_walk_forward_windows,
)
from backend.domain.instruments import InstrumentSpec
from backend.domain.signals import PortfolioView, Signal
from backend.market_data.schemas import Candle, CandleBatch, CandlePrice
from backend.risk.engine import RiskPolicy
from backend.simulation.engine import SimulationCosts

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
        "adverse_gap",
        "stale_quote",
        "latency_one_bar",
    }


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

    first = run_backtest(original, CycleStrategy(), make_spec(), make_costs(), make_request())
    second = run_backtest(altered, CycleStrategy(), make_spec(), make_costs(), make_request())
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


def test_block_bootstrap_is_seeded_and_short_samples_are_inconclusive() -> None:
    values = [Decimal(index - 15) / Decimal("10000") for index in range(40)]

    assert _block_bootstrap_mean_ci(values, seed=42) == _block_bootstrap_mean_ci(
        values,
        seed=42,
    )
    assert _block_bootstrap_mean_ci(values[:29], seed=42) is None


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
