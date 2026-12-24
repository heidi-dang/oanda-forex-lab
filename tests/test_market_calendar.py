from __future__ import annotations

from datetime import UTC, datetime, timedelta

from backend.market_data.calendar import (
    DEFAULT_MARKET_CALENDAR,
    MarketCalendar,
    MarketClosureInterval,
)
from backend.market_data.schemas import CandleBatch
from backend.simulation.engine import _history_as_of, run_simulation
from backend.strategies.baselines import NoTradeStrategy, _eligible_candles
from tests.test_phase2_simulation import (
    make_bar,
    make_config,
    make_costs,
    make_instrument_spec,
)


def _candle_batch(
    times: tuple[datetime, ...],
    *,
    calendar: MarketCalendar = DEFAULT_MARKET_CALENDAR,
) -> CandleBatch:
    candles = tuple(
        make_bar(
            index,
            bid_open="1.1000",
            bid_close="1.1000",
            ask_open="1.1002",
            ask_close="1.1002",
        ).model_copy(update={"time": instant})
        for index, instant in enumerate(times)
    )
    return CandleBatch.build(
        instrument="EUR_USD",
        granularity="M15",
        source="synthetic_fixture",
        candles=candles,
        calendar=calendar,
    )


def test_default_calendar_handles_spring_dst_weekend_without_false_gap() -> None:
    friday = datetime(2026, 3, 6, 21, 45, tzinfo=UTC)
    sunday_open = datetime(2026, 3, 8, 21, 0, tzinfo=UTC)

    assert DEFAULT_MARKET_CALENDAR.is_scheduled_closure_gap(friday, sunday_open, "M15")
    assert not DEFAULT_MARKET_CALENDAR.is_scheduled_closure_gap(
        datetime(2026, 3, 10, 14, 0, tzinfo=UTC),
        datetime(2026, 3, 10, 14, 30, tzinfo=UTC),
        "M15",
    )


def test_versioned_holiday_closure_is_recorded_and_does_not_fabricate_bars() -> None:
    calendar = MarketCalendar(
        version="fx-ny-weekly-with-synthetic-holiday-v1",
        closures=(
            MarketClosureInterval(
                start=datetime(2026, 12, 24, 10, 15, tzinfo=UTC),
                end=datetime(2026, 12, 24, 13, 0, tzinfo=UTC),
            ),
        ),
    )
    times = (
        datetime(2026, 12, 24, 10, 0, tzinfo=UTC),
        datetime(2026, 12, 24, 13, 0, tzinfo=UTC),
        datetime(2026, 12, 24, 13, 15, tzinfo=UTC),
    )
    batch = _candle_batch(times, calendar=calendar)
    result = run_simulation(
        batch,
        NoTradeStrategy(),
        make_instrument_spec(),
        make_costs(),
        make_config(),
    )
    history = _history_as_of(
        batch,
        times[-1] + timedelta(minutes=15),
        timedelta(minutes=15),
        end_index=2,
        maximum_history_bars=10,
    )

    assert batch.calendar_version == calendar.version
    assert result.scheduled_closure_count == 1
    assert result.data_gap_count == 0
    assert len(history.candles) == 3
    assert len(_eligible_candles(batch, times[-1] + timedelta(minutes=15))) == 3
    assert len(batch.candles) == 3


def test_missing_open_session_bar_is_still_counted_as_unplanned_data_gap() -> None:
    times = (
        datetime(2026, 3, 10, 14, 0, tzinfo=UTC),
        datetime(2026, 3, 10, 14, 15, tzinfo=UTC),
        datetime(2026, 3, 10, 14, 45, tzinfo=UTC),
    )
    result = run_simulation(
        _candle_batch(times),
        NoTradeStrategy(),
        make_instrument_spec(),
        make_costs(),
        make_config(),
    )

    assert result.data_gap_count == 1
    assert result.scheduled_closure_count == 0
    assert len(_eligible_candles(_candle_batch(times), times[-1] + timedelta(minutes=15))) == 1


def test_calendar_closure_metadata_changes_the_dataset_hash() -> None:
    times = (
        datetime(2026, 12, 24, 10, 0, tzinfo=UTC),
        datetime(2026, 12, 24, 13, 0, tzinfo=UTC),
    )
    default_batch = _candle_batch(times)
    holiday_calendar = MarketCalendar(
        version="fx-ny-weekly-with-synthetic-holiday-v1",
        closures=(
            MarketClosureInterval(
                start=datetime(2026, 12, 24, 10, 15, tzinfo=UTC),
                end=datetime(2026, 12, 24, 13, 0, tzinfo=UTC),
            ),
        ),
    )
    holiday_batch = _candle_batch(times, calendar=holiday_calendar)
    assert default_batch.dataset_hash != holiday_batch.dataset_hash
