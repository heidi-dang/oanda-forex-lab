from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest

from backend.domain.signals import PortfolioView
from backend.market_data.schemas import CandleBatch, CandlePrice
from backend.strategies import baselines
from backend.strategies.baselines import (
    DonchianBreakoutStrategy,
    DonchianParams,
    EmaCrossParams,
    EmaCrossStrategy,
    NoTradeStrategy,
    RegimeFilter,
    RegimeFilterParams,
    RsiRevertParams,
    RsiRevertStrategy,
    StrategyNoEntry,
    exponential_moving_average,
    relative_strength_index,
)
from tests.phase2_helpers import make_batch


def test_ema_is_sma_seeded_and_deterministic() -> None:
    result = exponential_moving_average([Decimal("1"), Decimal("2"), Decimal("3"), Decimal("4")], 2)

    assert result == (
        None,
        Decimal("1.5"),
        Decimal("2.5"),
        Decimal("3.5"),
    )


def test_rsi_uses_wilder_seed_and_handles_flat_series() -> None:
    rising_and_falling = relative_strength_index(
        [Decimal("1"), Decimal("2"), Decimal("1"), Decimal("2")], 2
    )
    flat = relative_strength_index([Decimal("1"), Decimal("1"), Decimal("1")], 2)

    assert rising_and_falling[2:] == (Decimal("50"), Decimal("75"))
    assert flat[-1] == Decimal("50")


def test_ema_cross_emits_closed_bar_signal_without_future_leakage() -> None:
    batch = make_batch(["3", "2", "1", "2", "3"])
    later_data = make_batch(["3", "2", "1", "2", "3", "100", "101"])
    as_of = batch.candles[-1].time + timedelta(minutes=15)
    portfolio = PortfolioView(nav=Decimal("10000"))
    strategy = EmaCrossStrategy(EmaCrossParams(fast_period=2, slow_period=3, atr_period=2))

    signal = strategy.on_bar(batch, portfolio, as_of=as_of)
    future_extended_signal = strategy.on_bar(later_data, portfolio, as_of=as_of)

    assert signal is not None
    assert signal.side == "LONG"
    assert signal.strategy_id == "EMA_CROSS"
    assert signal.bar_end_utc == as_of
    assert signal.stop_distance is not None and signal.stop_distance > 0
    assert signal == future_extended_signal
    assert not hasattr(signal, "units")
    assert not hasattr(signal, "account_id")


def test_ema_cross_emits_symmetric_short_intent() -> None:
    batch = make_batch(["1", "2", "3", "2", "1"])
    strategy = EmaCrossStrategy(EmaCrossParams(fast_period=2, slow_period=3, atr_period=2))

    signal = strategy.on_bar(
        batch,
        PortfolioView(nav=Decimal("10000")),
        as_of=batch.candles[-1].time + timedelta(minutes=15),
    )

    assert signal is not None
    assert signal.side == "SHORT"
    assert signal.reason_codes == ("EMA_CROSS_DOWN",)


def test_ema_opposite_cross_reduces_existing_position(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch = make_batch(["3", "3", "3", "2"])
    strategy = EmaCrossStrategy(EmaCrossParams(fast_period=2, slow_period=3, atr_period=2))

    def fake_ema(values, period):
        if period == 2:
            return (None, Decimal("3"), Decimal("3"), Decimal("2"))
        return (None, Decimal("2"), Decimal("2"), Decimal("3"))

    monkeypatch.setattr(baselines, "exponential_moving_average", fake_ema)
    monkeypatch.setattr(baselines, "_atr", lambda candles, period: None)

    result = strategy.on_bar(
        batch,
        PortfolioView(position_units=Decimal("10"), nav=Decimal("10000")),
        as_of=batch.candles[-1].time + timedelta(minutes=15),
    )

    assert result is not None
    assert getattr(result, "side", None) == "FLAT"
    assert getattr(result, "reason_codes", ()) == ("EMA_CROSS_DOWN_EXIT",)


def test_strategy_reports_nonpositive_atr_and_never_emits_an_unprotected_entry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch = make_batch(["3", "2", "1", "2", "3"])
    strategy = EmaCrossStrategy(EmaCrossParams(fast_period=2, slow_period=3, atr_period=2))
    monkeypatch.setattr(baselines, "_atr", lambda candles, period: Decimal("0"))

    result = strategy.on_bar(
        batch,
        PortfolioView(nav=Decimal("10000")),
        as_of=batch.candles[-1].time + timedelta(minutes=15),
    )

    assert isinstance(result, StrategyNoEntry)
    assert result.reason_codes == ("ATR_NOT_POSITIVE",)


def test_strategy_parameters_cannot_be_replaced_or_drift_from_the_frozen_hash() -> None:
    strategy = EmaCrossStrategy(EmaCrossParams(fast_period=2, slow_period=3, atr_period=2))
    with pytest.raises(AttributeError):
        strategy.params = EmaCrossParams(fast_period=3, slow_period=4, atr_period=2)  # type: ignore[misc]

    strategy._params = EmaCrossParams(fast_period=3, slow_period=4, atr_period=2)
    with pytest.raises(RuntimeError, match="changed after initialization"):
        strategy.on_bar(
            make_batch(["3", "2", "1", "2", "3"]),
            PortfolioView(nav=Decimal("10000")),
            as_of=make_batch(["3", "2", "1", "2", "3"]).candles[-1].time + timedelta(minutes=15),
        )


def test_rsi_reversion_waits_for_recovery_and_exits_at_mean() -> None:
    batch = make_batch(["10", "9", "8", "9"])
    as_of = batch.candles[-1].time + timedelta(minutes=15)
    params = RsiRevertParams(
        period=2,
        lower_threshold=Decimal("30"),
        upper_threshold=Decimal("70"),
        trend_fast_period=2,
        trend_slow_period=3,
        atr_period=2,
        max_trend_atr_multiple=Decimal("5"),
    )
    strategy = RsiRevertStrategy(params)

    entry = strategy.on_bar(
        batch,
        PortfolioView(nav=Decimal("10000")),
        as_of=as_of,
    )
    exit_signal = strategy.on_bar(
        batch,
        PortfolioView(position_units=Decimal("10"), nav=Decimal("10000")),
        as_of=as_of,
    )

    assert entry is not None and entry.side == "LONG"
    assert entry.reason_codes == ("RSI_RECOVERED_FROM_OVERSOLD", "RANGE_REGIME")
    assert exit_signal is not None and exit_signal.side == "FLAT"
    assert exit_signal.reason_codes == ("RSI_MEAN_REACHED",)


@pytest.mark.parametrize(
    ("previous", "current", "expected_side"),
    (
        (Decimal("29"), Decimal("30"), "LONG"),
        (Decimal("71"), Decimal("70"), "SHORT"),
    ),
)
def test_rsi_entry_threshold_equality_is_inclusive(
    monkeypatch: pytest.MonkeyPatch,
    previous: Decimal,
    current: Decimal,
    expected_side: str,
) -> None:
    batch = make_batch(["10", "10", "10", "10"])
    strategy = RsiRevertStrategy(
        RsiRevertParams(
            period=2,
            lower_threshold=Decimal("30"),
            upper_threshold=Decimal("70"),
            trend_fast_period=2,
            trend_slow_period=3,
            atr_period=2,
        )
    )
    monkeypatch.setattr(
        baselines,
        "relative_strength_index",
        lambda values, period: (None, None, previous, current),
    )
    monkeypatch.setattr(baselines, "_atr", lambda candles, period: Decimal("0.001"))

    result = strategy.on_bar(
        batch,
        PortfolioView(nav=Decimal("10000")),
        as_of=batch.candles[-1].time + timedelta(minutes=15),
    )

    assert result is not None
    assert getattr(result, "side", None) == expected_side


def test_rsi_reducing_exit_is_not_suppressed_by_a_changed_trend_regime() -> None:
    batch = make_batch(["10", "9", "8", "9"])
    as_of = batch.candles[-1].time + timedelta(minutes=15)
    strategy = RsiRevertStrategy(
        RsiRevertParams(
            period=2,
            lower_threshold=Decimal("30"),
            upper_threshold=Decimal("70"),
            trend_fast_period=2,
            trend_slow_period=3,
            atr_period=2,
            max_trend_atr_multiple=Decimal("0.001"),
        )
    )

    exit_signal = strategy.on_bar(
        batch,
        PortfolioView(position_units=Decimal("10"), nav=Decimal("10000")),
        as_of=as_of,
    )

    assert exit_signal is not None
    assert getattr(exit_signal, "side", None) == "FLAT"
    assert getattr(exit_signal, "reason_codes", ()) == ("RSI_MEAN_REACHED",)


def test_rsi_reversion_emits_symmetric_short_and_bounded_time_exit() -> None:
    batch = make_batch(["8", "9", "10", "9"])
    as_of = batch.candles[-1].time + timedelta(minutes=15)
    params = RsiRevertParams(
        period=2,
        lower_threshold=Decimal("30"),
        upper_threshold=Decimal("70"),
        trend_fast_period=2,
        trend_slow_period=3,
        atr_period=2,
        max_trend_atr_multiple=Decimal("5"),
        maximum_holding_bars=2,
    )
    strategy = RsiRevertStrategy(params)

    entry = strategy.on_bar(batch, PortfolioView(nav=Decimal("10000")), as_of=as_of)
    held_bar = make_batch(["10"])
    time_exit = strategy.on_bar(
        held_bar,
        PortfolioView(
            position_units=Decimal("-10"),
            bars_held=2,
            nav=Decimal("10000"),
        ),
        as_of=held_bar.candles[-1].time + timedelta(minutes=15),
    )

    assert entry is not None and entry.side == "SHORT"
    assert entry.reason_codes == ("RSI_REVERTED_FROM_OVERBOUGHT", "RANGE_REGIME")
    assert time_exit is not None and time_exit.side == "FLAT"
    assert time_exit.reason_codes == ("RSI_MAX_HOLD_EXIT",)


def test_donchian_breakout_excludes_current_bar_from_channel() -> None:
    batch = make_batch(["10", "10", "10", "11"])
    bars = list(batch.candles)
    current = bars[-1]
    assert current.mid is not None
    bars[-1] = current.model_copy(
        update={
            "mid": CandlePrice(
                o=current.mid.open,
                h=Decimal("12"),
                l=current.mid.low,
                c=current.mid.close,
            )
        }
    )
    batch = CandleBatch.build(
        instrument="EUR_USD",
        granularity="M15",
        source="synthetic_fixture",
        candles=tuple(bars),
    )
    strategy = DonchianBreakoutStrategy(DonchianParams(channel_period=3, atr_period=2))
    as_of = batch.candles[-1].time + timedelta(minutes=15)

    signal = strategy.on_bar(
        batch,
        PortfolioView(nav=Decimal("10000")),
        as_of=as_of,
    )

    assert signal is not None
    assert signal.side == "LONG"
    assert signal.reason_codes == ("DONCHIAN_UPPER_BREAKOUT",)


def test_donchian_breakout_emits_symmetric_short_and_bounded_time_exit() -> None:
    batch = make_batch(["10", "10", "10", "9"])
    strategy = DonchianBreakoutStrategy(
        DonchianParams(channel_period=3, atr_period=2, maximum_holding_bars=2)
    )
    as_of = batch.candles[-1].time + timedelta(minutes=15)

    entry = strategy.on_bar(
        batch,
        PortfolioView(nav=Decimal("10000")),
        as_of=as_of,
    )
    held_bar = make_batch(["10"])
    time_exit = strategy.on_bar(
        held_bar,
        PortfolioView(
            position_units=Decimal("-10"),
            bars_held=2,
            nav=Decimal("10000"),
        ),
        as_of=held_bar.candles[-1].time + timedelta(minutes=15),
    )

    assert entry is not None and entry.side == "SHORT"
    assert entry.reason_codes == ("DONCHIAN_LOWER_BREAKOUT",)
    assert time_exit is not None and time_exit.side == "FLAT"
    assert time_exit.reason_codes == ("DONCHIAN_MAX_HOLD_EXIT",)


def test_donchian_exit_remains_available_when_atr_is_invalid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch = make_batch(["10", "10", "10", "9"])
    strategy = DonchianBreakoutStrategy(DonchianParams(channel_period=3, atr_period=2))
    monkeypatch.setattr(baselines, "_atr", lambda candles, period: None)

    exit_signal = strategy.on_bar(
        batch,
        PortfolioView(position_units=Decimal("10"), nav=Decimal("10000")),
        as_of=batch.candles[-1].time + timedelta(minutes=15),
    )

    assert exit_signal is not None
    assert getattr(exit_signal, "side", None) == "FLAT"
    assert getattr(exit_signal, "reason_codes", ()) == ("DONCHIAN_LOWER_CHANNEL_EXIT",)


def test_strategies_ignore_incomplete_bars_and_reset_warmup_after_data_gap() -> None:
    incomplete = make_batch(
        ["3", "2", "1", "2", "3"],
        complete=[True, True, True, True, False],
    )
    strategy = EmaCrossStrategy(EmaCrossParams(fast_period=2, slow_period=3, atr_period=2))
    as_of = incomplete.candles[-1].time + timedelta(minutes=15)
    portfolio = PortfolioView(nav=Decimal("10000"))
    assert strategy.on_bar(incomplete, portfolio, as_of=as_of) is None

    gap_batch = make_batch(["3", "2", "1", "2", "3"])
    bars = list(gap_batch.candles)
    bars[-1] = bars[-1].model_copy(update={"time": bars[-1].time + timedelta(minutes=15)})
    gap_batch = CandleBatch.build(
        instrument="EUR_USD",
        granularity="M15",
        source="synthetic_fixture",
        candles=tuple(bars),
    )
    gap_as_of = gap_batch.candles[-1].time + timedelta(minutes=15)
    assert strategy.on_bar(gap_batch, portfolio, as_of=gap_as_of) is None


def test_no_trade_control_never_emits_a_signal() -> None:
    batch = make_batch(["1.10", "1.11", "1.09"])
    signal = NoTradeStrategy().on_bar(
        batch,
        PortfolioView(nav=Decimal("10000")),
        as_of=batch.candles[-1].time + timedelta(minutes=15),
    )

    assert signal is None


def test_regime_filter_classifies_trailing_data_and_blocks_disallowed_regime() -> None:
    params = RegimeFilterParams(
        trend_fast_period=2,
        trend_slow_period=3,
        atr_period=2,
        max_trend_atr_multiple=Decimal("0.001"),
        allowed_regimes=("RANGE",),
    )
    regime_filter = RegimeFilter(params)
    range_batch = make_batch(["1.10", "1.10", "1.10", "1.10"])
    trend_batch = make_batch(["1.10", "1.11", "1.12", "1.13"])
    as_of = range_batch.candles[-1].time + timedelta(minutes=15)

    range_assessment = regime_filter.assess(range_batch, as_of=as_of)
    trend_assessment = regime_filter.assess(trend_batch, as_of=as_of)
    future_extended = make_batch(["1.10", "1.11", "1.12", "1.13", "2.00", "3.00"])
    past_assessment = regime_filter.assess(future_extended, as_of=as_of)

    assert range_assessment.classification == "RANGE"
    assert range_assessment.entry_allowed is True
    assert trend_assessment.classification == "TRENDING"
    assert trend_assessment.entry_allowed is False
    assert trend_assessment.reason_codes == ("REGIME_TRENDING",)
    assert trend_assessment == past_assessment


def test_regime_filter_fails_closed_until_indicator_warmup_completes() -> None:
    assessment = RegimeFilter().assess(
        make_batch(["1.10", "1.11"]),
        as_of=make_batch(["1.10", "1.11"]).candles[-1].time + timedelta(minutes=15),
    )

    assert assessment.classification == "UNKNOWN"
    assert assessment.entry_allowed is False
    assert assessment.reason_codes == ("REGIME_WARMUP_OR_INVALID",)


def test_strategy_parameters_reject_invalid_bounds() -> None:
    with pytest.raises(ValueError, match="Fast EMA"):
        EmaCrossParams(fast_period=50, slow_period=50)
    with pytest.raises(ValueError, match="less than 50"):
        RsiRevertParams(
            lower_threshold=Decimal("80"),
            upper_threshold=Decimal("70"),
        )
