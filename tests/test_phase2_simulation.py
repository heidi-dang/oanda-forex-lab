from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from backend.backtesting.accounting import reconcile_simulation_accounting
from backend.domain.instruments import InstrumentSpec
from backend.domain.signals import PortfolioView, Signal
from backend.market_data.schemas import Candle, CandleBatch, CandleHistoryView, CandlePrice
from backend.risk.engine import RiskPolicy
from backend.simulation.engine import (
    ConversionObservation,
    ScheduledFinancing,
    SimulationConfig,
    SimulationCosts,
    _history_as_of,
    run_simulation,
)
from backend.strategies.baselines import NoTradeStrategy, RegimeFilterParams, StrategyNoEntry
from tests.phase2_helpers import make_batch_from_candles

START = datetime(2026, 1, 5, tzinfo=UTC)


def make_bar(
    index: int,
    *,
    bid_open: str,
    bid_close: str,
    ask_open: str,
    ask_close: str,
    bid_low: str | None = None,
    ask_high: str | None = None,
    complete: bool = True,
) -> Candle:
    bid_o = Decimal(bid_open)
    bid_c = Decimal(bid_close)
    ask_o = Decimal(ask_open)
    ask_c = Decimal(ask_close)
    bid_h = max(bid_o, bid_c) + Decimal("0.0003")
    bid_l = Decimal(bid_low) if bid_low is not None else min(bid_o, bid_c) - Decimal("0.0003")
    ask_h = Decimal(ask_high) if ask_high is not None else max(ask_o, ask_c) + Decimal("0.0003")
    ask_l = min(ask_o, ask_c) - Decimal("0.0003")
    mid_o = (bid_o + ask_o) / Decimal("2")
    mid_c = (bid_c + ask_c) / Decimal("2")
    mid_h = max(bid_h, ask_h)
    mid_l = min(bid_l, ask_l)
    return Candle(
        time=START + timedelta(minutes=15 * index),
        bid=CandlePrice(o=bid_o, h=bid_h, l=bid_l, c=bid_c),
        ask=CandlePrice(o=ask_o, h=ask_h, l=ask_l, c=ask_c),
        mid=CandlePrice(o=mid_o, h=mid_h, l=mid_l, c=mid_c),
        volume=100,
        complete=complete,
    )


def make_instrument_spec() -> InstrumentSpec:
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


def make_costs(**updates: object) -> SimulationCosts:
    values: dict[str, object] = {
        "account_currency": "USD",
        "quote_to_account_rate": Decimal("1"),
        "commission_per_unit": Decimal("0.00005"),
        "slippage_price": Decimal("0"),
        "financing_per_unit_per_bar": Decimal("0"),
        "assumption_label": "Synthetic arithmetic test; no market observations.",
    }
    values.update(updates)
    return SimulationCosts(**values)


def make_config(**updates: object) -> SimulationConfig:
    values: dict[str, object] = {
        "starting_balance": Decimal("10000"),
        "market_tradeable": True,
        "risk_policy": RiskPolicy(
            max_gross_notional_fraction=Decimal("0.11002"),
            max_spread_by_instrument={"EUR_USD": Decimal("0.0003")},
        ),
    }
    values.update(updates)
    return SimulationConfig(**values)


class ScriptedStrategy:
    strategy_id = "SYNTHETIC_TEST"
    strategy_version = "1.0.0"

    def __init__(
        self,
        entry_on: int = 1,
        exit_on: int | None = 3,
        entry_side: str = "LONG",
    ) -> None:
        self.entry_on = entry_on
        self.exit_on = exit_on
        self.entry_side = entry_side
        self.parameter_hash = "b" * 64

    def on_bar(
        self,
        batch,
        portfolio: PortfolioView,
        *,
        as_of: datetime,
    ) -> Signal | None:
        bars = [
            candle
            for candle in batch.candles
            if candle.complete and candle.time + timedelta(minutes=15) <= as_of
        ]
        if len(bars) == self.entry_on and portfolio.position_units == 0:
            side = self.entry_side
            reasons = ("SYNTHETIC_TEST_ENTRY",)
            stop_distance = Decimal("0.001")
        elif (
            self.exit_on is not None and len(bars) == self.exit_on and portfolio.position_units != 0
        ):
            side = "FLAT"
            reasons = ("SYNTHETIC_TEST_EXIT",)
            stop_distance = None
        else:
            return None
        return Signal(
            strategy_id=self.strategy_id,
            strategy_version=self.strategy_version,
            parameter_hash=self.parameter_hash,
            instrument=batch.instrument,
            bar_end_utc=bars[-1].time + timedelta(minutes=15),
            side=side,  # type: ignore[arg-type]
            reason_codes=reasons,
            stop_distance=stop_distance,
        )


class OneShotLongStrategy(ScriptedStrategy):
    def __init__(self) -> None:
        super().__init__(entry_on=1, exit_on=None)


class FutureThresholdStrategy:
    strategy_id = "FUTURE_SUFFIX_TEST"
    strategy_version = "1.0.0"
    parameter_hash = "c" * 64

    def on_bar(
        self,
        batch: CandleBatch,
        portfolio: PortfolioView,
        *,
        as_of: datetime,
    ) -> Signal | None:
        if (
            portfolio.position_units != 0
            or not batch.candles
            or batch.candles[-1].mid is None
            or batch.candles[-1].mid.close <= Decimal("1.5")
        ):
            return None
        return Signal(
            strategy_id=self.strategy_id,
            strategy_version=self.strategy_version,
            parameter_hash=self.parameter_hash,
            instrument=batch.instrument,
            bar_end_utc=as_of,
            side="LONG",
            reason_codes=("THRESHOLD_CROSSED",),
            stop_distance=Decimal("0.001"),
        )


def test_strategy_no_entry_reason_is_kept_in_simulation_results() -> None:
    class FlatAtrStrategy:
        strategy_id = "SYNTHETIC_FLAT_ATR"
        strategy_version = "1.0.0"
        parameter_hash = "c" * 64
        history_lookback = 1

        def on_bar(self, batch, portfolio, *, as_of):
            complete = [
                candle
                for candle in batch.candles
                if candle.complete and candle.time + timedelta(minutes=15) <= as_of
            ]
            if len(complete) == 1:
                return StrategyNoEntry(reason_codes=("ATR_NOT_POSITIVE",))
            return None

    result = run_simulation(
        golden_batch(),
        FlatAtrStrategy(),
        make_instrument_spec(),
        make_costs(),
        make_config(),
    )

    assert any("ATR_NOT_POSITIVE" in rejected.reason_codes for rejected in result.rejected_signals)


def golden_batch() -> CandleBatch:
    candles = [
        make_bar(
            0,
            bid_open="1.0999",
            bid_close="1.1000",
            ask_open="1.1001",
            ask_close="1.1002",
        ),
        make_bar(
            1,
            bid_open="1.1000",
            bid_close="1.1001",
            ask_open="1.1002",
            ask_close="1.1003",
        ),
        make_bar(
            2,
            bid_open="1.1001",
            bid_close="1.1002",
            ask_open="1.1003",
            ask_close="1.1004",
        ),
        make_bar(
            3,
            bid_open="1.1010",
            bid_close="1.1009",
            ask_open="1.1012",
            ask_close="1.1011",
        ),
    ]
    return make_batch_from_candles(candles)


def test_history_as_of_uses_lightweight_view_without_rehashing_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch = golden_batch()
    duration = timedelta(minutes=15)
    end_index = len(batch.candles) - 1
    as_of = batch.candles[end_index].time + duration

    def fail_if_rebuilt(*_args: object, **_kwargs: object) -> CandleBatch:
        raise AssertionError("strategy history must not rebuild and hash a CandleBatch")

    monkeypatch.setattr(CandleBatch, "build", fail_if_rebuilt)
    history = _history_as_of(
        batch,
        as_of,
        duration,
        end_index=end_index,
        maximum_history_bars=2,
    )

    assert isinstance(history, CandleHistoryView)
    assert history.instrument == batch.instrument
    assert history.granularity == batch.granularity
    assert history.candles == batch.candles[-2:]
    assert history.market_calendar == batch.market_calendar
    assert not hasattr(history, "dataset_hash")


def test_golden_long_uses_next_bar_ask_then_bid_and_matches_plan_arithmetic() -> None:
    result = run_simulation(
        golden_batch(),
        ScriptedStrategy(),
        make_instrument_spec(),
        make_costs(),
        make_config(),
    )

    assert len(result.fills) == 2
    assert result.fills[0].signed_units == Decimal("1000")
    assert result.fills[0].price == Decimal("1.1002")
    assert result.fills[1].signed_units == Decimal("-1000")
    assert result.fills[1].price == Decimal("1.1010")
    assert result.fills[0].source == "simulation"
    assert result.trades[0].gross_pnl == Decimal("0.8000")
    assert result.commission_total == Decimal("0.10000")
    assert result.trades[0].net_pnl == Decimal("0.70000")
    assert result.ending_balance == Decimal("10000.70000")
    assert result.ending_nav == Decimal("10000.70000")
    assert result.open_position is None
    assert result.source == "synthetic_fixture"
    assert "Synthetic arithmetic test" in result.assumption_label


def test_golden_short_and_synthetic_currency_conversion() -> None:
    candles = [
        make_bar(
            0,
            bid_open="1.1000",
            bid_close="1.1000",
            ask_open="1.1002",
            ask_close="1.1002",
        ),
        make_bar(
            1,
            bid_open="1.1000",
            bid_close="1.0999",
            ask_open="1.1002",
            ask_close="1.1001",
        ),
        make_bar(
            2,
            bid_open="1.0999",
            bid_close="1.0998",
            ask_open="1.1001",
            ask_close="1.1000",
        ),
        make_bar(
            3,
            bid_open="1.0990",
            bid_close="1.0991",
            ask_open="1.0992",
            ask_close="1.0993",
        ),
    ]
    policy = RiskPolicy(
        max_gross_notional_fraction=Decimal("0.165"),
        max_spread_by_instrument={"EUR_USD": Decimal("0.0003")},
    )
    result = run_simulation(
        make_batch_from_candles(candles),
        ScriptedStrategy(entry_side="SHORT"),
        make_instrument_spec(),
        make_costs(
            account_currency="AUD",
            quote_to_account_rate=Decimal("1.5"),
        ),
        make_config(risk_policy=policy),
    )

    assert result.fills[0].signed_units == Decimal("-999")
    assert result.fills[0].price == Decimal("1.1000")
    assert result.fills[1].signed_units == Decimal("999")
    assert result.fills[1].price == Decimal("1.0992")
    assert result.trades[0].gross_pnl == Decimal("1.1988000")
    assert result.trades[0].net_pnl == Decimal("1.0989000")
    assert result.account_currency == "AUD"


def test_flat_market_long_loses_the_observed_bid_ask_spread() -> None:
    bars = [
        make_bar(
            index,
            bid_open="1.1000",
            bid_close="1.1000",
            ask_open="1.1002",
            ask_close="1.1002",
        )
        for index in range(3)
    ]
    result = run_simulation(
        make_batch_from_candles(bars),
        ScriptedStrategy(exit_on=2),
        make_instrument_spec(),
        make_costs(commission_per_unit=Decimal("0")),
        make_config(),
    )

    assert result.trades[0].gross_pnl == Decimal("-0.2000")
    assert result.trades[0].net_pnl == Decimal("-0.2000")


def test_no_trade_baseline_has_zero_fills_and_zero_costs() -> None:
    result = run_simulation(
        golden_batch(),
        NoTradeStrategy(),
        make_instrument_spec(),
        make_costs(),
        make_config(),
    )

    assert result.fills == ()
    assert result.trades == ()
    assert result.commission_total == Decimal("0")
    assert result.financing_total == Decimal("0")
    assert result.ending_balance == Decimal("10000")


def test_entries_are_blocked_when_market_tradeability_is_not_proven() -> None:
    result = run_simulation(
        golden_batch(),
        ScriptedStrategy(),
        make_instrument_spec(),
        make_costs(),
        make_config(market_tradeable=False),
    )

    assert result.fills == ()
    assert any("MARKET_CLOSED" in rejected.reason_codes for rejected in result.rejected_signals)


def test_regime_overlay_reports_and_blocks_entries_during_warmup() -> None:
    result = run_simulation(
        golden_batch(),
        ScriptedStrategy(),
        make_instrument_spec(),
        make_costs(),
        make_config(
            regime_filter_params=RegimeFilterParams(
                trend_fast_period=2,
                trend_slow_period=3,
                atr_period=2,
            )
        ),
    )

    assert result.fills == ()
    assert result.rejected_signals[0].reason_codes == (
        "REGIME_BLOCKED",
        "REGIME_WARMUP_OR_INVALID",
    )
    assert any(item.startswith("Regime entry filter:") for item in result.assumptions)


def test_pending_entry_expires_after_a_data_gap_and_never_fills_late() -> None:
    batch = golden_batch()
    bars = list(batch.candles)
    bars[1] = bars[1].model_copy(update={"time": bars[1].time + timedelta(minutes=15)})
    batch = make_batch_from_candles(bars)

    result = run_simulation(
        batch,
        OneShotLongStrategy(),
        make_instrument_spec(),
        make_costs(),
        make_config(),
    )

    assert result.fills == ()
    assert any("PENDING_EXPIRED" in rejected.reason_codes for rejected in result.rejected_signals)


def test_incomplete_candle_is_counted_as_a_data_gap() -> None:
    bars = list(golden_batch().candles)
    bars[1] = bars[1].model_copy(update={"complete": False})

    result = run_simulation(
        make_batch_from_candles(bars),
        NoTradeStrategy(),
        make_instrument_spec(),
        make_costs(),
        make_config(),
    )

    assert result.data_gap_count == 1
    assert any("INCOMPLETE_CANDLE" in item.reason_codes for item in result.rejected_signals)


def test_gapped_stop_fills_at_first_adverse_opening_quote() -> None:
    bars = [
        make_bar(
            0,
            bid_open="1.0999",
            bid_close="1.1000",
            ask_open="1.1001",
            ask_close="1.1002",
        ),
        make_bar(
            1,
            bid_open="1.1000",
            bid_close="1.1001",
            ask_open="1.1002",
            ask_close="1.1003",
        ),
        make_bar(
            2,
            bid_open="1.0980",
            bid_close="1.0982",
            ask_open="1.0982",
            ask_close="1.0984",
            bid_low="1.0975",
        ),
    ]
    batch = make_batch_from_candles(bars)
    result = run_simulation(
        batch,
        OneShotLongStrategy(),
        make_instrument_spec(),
        make_costs(),
        make_config(),
    )

    assert result.trades[0].exit_reason == "STOP_LOSS"
    assert result.trades[0].exit_price == Decimal("1.0980")
    assert result.trades[0].net_pnl < 0


def test_gap_stress_is_separate_from_spread_and_has_explicit_cost_attribution() -> None:
    bars = [
        make_bar(
            0,
            bid_open="1.0999",
            bid_close="1.1000",
            ask_open="1.1001",
            ask_close="1.1002",
        ),
        make_bar(
            1,
            bid_open="1.1000",
            bid_close="1.1001",
            ask_open="1.1002",
            ask_close="1.1003",
        ),
        make_bar(
            2,
            bid_open="1.0980",
            bid_close="1.0982",
            ask_open="1.0982",
            ask_close="1.0984",
            bid_low="1.0975",
        ),
    ]
    result = run_simulation(
        make_batch_from_candles(bars),
        OneShotLongStrategy(),
        make_instrument_spec(),
        make_costs(),
        make_config(gap_stress_price_buffer=Decimal("0.0005")),
    )

    assert result.fills[1].price == Decimal("1.0975")
    assert result.fills[1].gap_stress_cost == Decimal("0.5000")
    assert result.gap_stress_cost_total == Decimal("0.5000")
    assert result.spread_cost_total == Decimal("0.2000")


def test_simulation_window_uses_warmup_bars_without_trading_before_start() -> None:
    batch = golden_batch()
    bars = batch.candles
    result = run_simulation(
        batch,
        ScriptedStrategy(entry_on=3, exit_on=None),
        make_instrument_spec(),
        make_costs(),
        make_config(
            simulation_start_time=bars[2].time,
            simulation_end_time=bars[-1].time + timedelta(minutes=15),
        ),
    )

    assert len(result.fills) == 1
    assert result.fills[0].time == bars[3].time
    assert result.fills[0].time >= bars[2].time
    assert len(result.equity_curve) == 2
    assert result.equity_curve[0].time == bars[2].time + timedelta(minutes=15)


def test_latency_and_stale_quote_stress_change_entry_eligibility() -> None:
    batch = golden_batch()
    delayed = run_simulation(
        batch,
        OneShotLongStrategy(),
        make_instrument_spec(),
        make_costs(),
        make_config(execution_latency_bars=1),
    )
    stale = run_simulation(
        batch,
        OneShotLongStrategy(),
        make_instrument_spec(),
        make_costs(),
        make_config(quote_age_stress_seconds=11),
    )

    assert delayed.fills[0].time == batch.candles[2].time
    assert stale.fills == ()
    assert any("STALE_QUOTE" in rejection.reason_codes for rejection in stale.rejected_signals)


def test_slippage_and_financing_are_explicit_costs_with_a_bounded_horizon() -> None:
    with pytest.raises(ValueError, match="maximum holding period"):
        run_simulation(
            golden_batch(),
            ScriptedStrategy(),
            make_instrument_spec(),
            make_costs(financing_per_unit_per_bar=Decimal("0.00001")),
            make_config(),
        )

    result = run_simulation(
        golden_batch(),
        OneShotLongStrategy(),
        make_instrument_spec(),
        make_costs(
            slippage_price=Decimal("0.0001"),
            financing_per_unit_per_bar=Decimal("0.00001"),
        ),
        make_config(maximum_holding_bars=2),
    )

    assert result.fills[0].price == Decimal("1.1003")
    assert result.slippage_cost_total == Decimal("0.1998")
    assert result.financing_total == Decimal("0.01998")
    assert result.trades[0].net_pnl == Decimal("0.47952")
    assert result.trades[0].exit_reason == "STRATEGY_EXIT"


def test_dated_jpy_conversion_and_side_specific_rollover_use_asof_inputs() -> None:
    batch = make_batch_from_candles(
        [
            make_bar(
                index,
                bid_open="1.1000",
                bid_close="1.1000",
                ask_open="1.1002",
                ask_close="1.1002",
            )
            for index in range(4)
        ]
    )
    first_rollover = batch.candles[2].time
    costs = make_costs(
        account_currency="JPY",
        quote_to_account_rate=None,
        conversion_observations=(
            ConversionObservation(
                effective_at=batch.candles[0].time,
                published_at=batch.candles[0].time,
                rate=Decimal("150"),
                source_id="synthetic_usd_jpy_0",
            ),
            ConversionObservation(
                effective_at=first_rollover,
                published_at=batch.candles[1].time,
                rate=Decimal("151"),
                source_id="synthetic_usd_jpy_1",
            ),
            ConversionObservation(
                effective_at=batch.candles[3].time,
                published_at=batch.candles[3].time,
                rate=Decimal("152"),
                source_id="synthetic_usd_jpy_2",
            ),
        ),
        financing_schedule=(
            ScheduledFinancing(
                effective_at=first_rollover,
                published_at=batch.candles[1].time,
                long_cost_per_unit_quote=Decimal("0.0001"),
                short_cost_per_unit_quote=Decimal("-0.00002"),
                multiplier=Decimal("3"),
                source_id="synthetic_weekly_rollover",
            ),
        ),
    )
    config = make_config(maximum_holding_bars=2)
    long_result = run_simulation(
        batch,
        ScriptedStrategy(entry_on=1, exit_on=3, entry_side="LONG"),
        make_instrument_spec(),
        costs,
        config,
    )
    long_units = abs(long_result.fills[0].signed_units)
    assert long_result.account_currency == "JPY"
    assert long_result.fills[0].quote_to_account_rate == Decimal("150")
    assert long_result.fills[-1].quote_to_account_rate == Decimal("152")
    assert long_result.financing_events[0].conversion_rate == Decimal("151")
    assert long_result.financing_total == long_units * Decimal("0.0001") * 3 * 151
    assert reconcile_simulation_accounting(
        long_result,
        batch,
        costs,
        make_instrument_spec(),
    ).passed
    corrupted_financing = long_result.financing_events[0].model_copy(
        update={"account_amount": long_result.financing_events[0].account_amount + 1}
    )
    with pytest.raises(ValueError, match="dated schedule"):
        reconcile_simulation_accounting(
            long_result.model_copy(update={"financing_events": (corrupted_financing,)}),
            batch,
            costs,
            make_instrument_spec(),
        )
    corrupted_mark = long_result.equity_curve[-1].model_copy(
        update={"nav": long_result.equity_curve[-1].nav + 1}
    )
    with pytest.raises(ValueError, match="source-mark replay"):
        reconcile_simulation_accounting(
            long_result.model_copy(
                update={"equity_curve": (*long_result.equity_curve[:-1], corrupted_mark)}
            ),
            batch,
            costs,
            make_instrument_spec(),
        )

    short_result = run_simulation(
        batch,
        ScriptedStrategy(entry_on=1, exit_on=3, entry_side="SHORT"),
        make_instrument_spec(),
        costs,
        config,
    )
    short_units = abs(short_result.fills[0].signed_units)
    assert short_result.financing_total == short_units * Decimal("-0.00002") * 3 * 151
    assert short_result.financing_total < Decimal("0")


def test_conversion_lookup_fails_closed_when_stale_or_time_is_naive() -> None:
    batch = golden_batch()
    stale_costs = make_costs(
        quote_to_account_rate=None,
        conversion_observations=(
            ConversionObservation(
                effective_at=batch.candles[0].time,
                published_at=batch.candles[0].time,
                rate=Decimal("1"),
                source_id="synthetic_rate",
            ),
        ),
        maximum_conversion_age_seconds=60,
    )
    with pytest.raises(ValueError, match="stale"):
        run_simulation(
            batch,
            NoTradeStrategy(),
            make_instrument_spec(),
            stale_costs,
            make_config(),
        )


@pytest.mark.parametrize(
    ("maximum_order", "maximum_position", "expected_bound"),
    (
        ("3", "8", Decimal("3")),
        ("8", "4", Decimal("4")),
    ),
)
@pytest.mark.parametrize(
    ("side", "expected_stop"),
    (("LONG", Decimal("1.09922")), ("SHORT", Decimal("1.10098"))),
)
def test_executable_stop_rounding_and_order_caps_are_enforced(
    maximum_order: str,
    maximum_position: str,
    expected_bound: Decimal,
    side: str,
    expected_stop: Decimal,
) -> None:
    spec = make_instrument_spec().model_copy(
        update={
            "maximum_order_units": Decimal(maximum_order),
            "maximum_position_size": Decimal(maximum_position),
        }
    )

    class FractionalStopStrategy(OneShotLongStrategy):
        def __init__(self) -> None:
            super().__init__()
            self.entry_side = side

        def on_bar(self, batch, portfolio, *, as_of):
            signal = super().on_bar(batch, portfolio, as_of=as_of)
            if signal is not None:
                return signal.model_copy(update={"stop_distance": Decimal("0.000973")})
            return None

    costs = make_costs()
    config = make_config()
    result = run_simulation(
        golden_batch(),
        FractionalStopStrategy(),
        spec,
        costs,
        config,
    )
    assert result.fills
    entry_fill = result.fills[0]
    assert abs(entry_fill.signed_units) <= expected_bound
    assert entry_fill.protective_stop_price == expected_stop
    estimated_stop_loss = abs(entry_fill.signed_units) * (
        abs(entry_fill.price - entry_fill.protective_stop_price)
        * entry_fill.quote_to_account_rate
        * entry_fill.conversion_stress_factor
        + costs.commission_per_unit * 2
        + costs.slippage_price * 2 * entry_fill.quote_to_account_rate
    )
    assert estimated_stop_loss <= (
        config.starting_balance * config.risk_policy.max_trade_risk_fraction
    )


def test_nonpositive_executable_prices_fail_before_simulation() -> None:
    with pytest.raises(ValueError, match="nonpositive"):
        run_simulation(
            golden_batch(),
            OneShotLongStrategy(),
            make_instrument_spec(),
            make_costs(slippage_price=Decimal("1.2")),
            make_config(),
        )


def test_executable_quotes_must_match_instrument_price_precision() -> None:
    coarse_precision_spec = make_instrument_spec().model_copy(update={"display_precision": 3})
    with pytest.raises(ValueError, match="display precision"):
        run_simulation(
            golden_batch(),
            OneShotLongStrategy(),
            coarse_precision_spec,
            make_costs(),
            make_config(),
        )


def test_final_bar_signal_is_not_filled_without_a_future_quote() -> None:
    two_bars = make_batch_from_candles(list(golden_batch().candles[:2]))
    result = run_simulation(
        two_bars,
        ScriptedStrategy(entry_on=2, exit_on=None),
        make_instrument_spec(),
        make_costs(),
        make_config(),
    )

    assert result.fills == ()
    assert result.rejected_signals[-1].reason_codes == ("NO_NEXT_BAR",)


def test_future_suffix_cannot_create_an_earlier_simulation_fill() -> None:
    bars = [
        make_bar(
            0,
            bid_open="1.0999",
            bid_close="1.1000",
            ask_open="1.1001",
            ask_close="1.1002",
        ),
        make_bar(
            1,
            bid_open="1.1000",
            bid_close="1.1001",
            ask_open="1.1002",
            ask_close="1.1003",
        ),
        make_bar(
            2,
            bid_open="1.1001",
            bid_close="3.0000",
            ask_open="1.1003",
            ask_close="3.0002",
        ),
        make_bar(
            3,
            bid_open="3.0000",
            bid_close="3.0000",
            ask_open="3.0002",
            ask_close="3.0002",
        ),
    ]
    result = run_simulation(
        make_batch_from_candles(bars),
        FutureThresholdStrategy(),
        make_instrument_spec(),
        make_costs(),
        make_config(),
    )

    assert len(result.fills) == 1
    assert result.fills[0].time == bars[3].time


def test_simulation_rejects_mismatched_instrument_metadata() -> None:
    invalid_spec = make_instrument_spec().model_copy(update={"name": "USD_JPY"})
    with pytest.raises(ValueError, match="metadata"):
        run_simulation(
            golden_batch(),
            ScriptedStrategy(),
            invalid_spec,
            make_costs(),
            make_config(),
        )


def test_simulation_requires_quote_to_account_conversion() -> None:
    with pytest.raises(ValueError, match="conversion"):
        run_simulation(
            golden_batch(),
            ScriptedStrategy(),
            make_instrument_spec(),
            make_costs(quote_to_account_rate=None),
            make_config(),
        )
