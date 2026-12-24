from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from backend.market_data.schemas import Candle, CandleBatch, CandlePrice


def make_batch(
    closes: list[str],
    *,
    granularity: str = "M15",
    complete: list[bool] | None = None,
    start: datetime = datetime(2026, 1, 5, tzinfo=UTC),
) -> CandleBatch:
    duration = timedelta(minutes=15) if granularity == "M15" else timedelta(hours=1)
    bars: list[Candle] = []
    for index, close_text in enumerate(closes):
        close = Decimal(close_text)
        spread = Decimal("0.0002")
        bars.append(
            Candle(
                time=start + duration * index,
                bid=CandlePrice(
                    o=close - spread / 2,
                    h=close + Decimal("0.001") - spread / 2,
                    l=close - Decimal("0.001") - spread / 2,
                    c=close - spread / 2,
                ),
                ask=CandlePrice(
                    o=close + spread / 2,
                    h=close + Decimal("0.001") + spread / 2,
                    l=close - Decimal("0.001") + spread / 2,
                    c=close + spread / 2,
                ),
                mid=CandlePrice(
                    o=close,
                    h=close + Decimal("0.001"),
                    l=close - Decimal("0.001"),
                    c=close,
                ),
                volume=100 + index,
                complete=(complete[index] if complete is not None else True),
            )
        )
    return CandleBatch.build(
        instrument="EUR_USD",
        granularity=granularity,  # type: ignore[arg-type]
        source="synthetic_fixture",
        candles=tuple(bars),
    )


def make_batch_from_candles(
    candles: list[Candle],
    *,
    granularity: str = "M15",
) -> CandleBatch:
    return CandleBatch.build(
        instrument="EUR_USD",
        granularity=granularity,  # type: ignore[arg-type]
        source="synthetic_fixture",
        candles=tuple(candles),
    )
