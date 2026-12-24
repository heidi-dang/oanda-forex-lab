"""Parse, normalize, and persist bounded candle batches."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, cast

from sqlalchemy.orm import Session

from backend.market_data.schemas import (
    Candle,
    CandleBatch,
    DataSource,
    Granularity,
    InstrumentName,
)
from backend.storage.models import DatasetManifestRecord, MarketCandleRecord


class MarketDataError(ValueError):
    """Sanitized and validated market-data failure."""


def parse_candle_batch(
    payload: dict[str, Any],
    *,
    instrument: InstrumentName,
    granularity: Granularity,
    source: DataSource,
) -> CandleBatch:
    if payload.get("instrument") != instrument or payload.get("granularity") != granularity:
        raise MarketDataError("Candle response did not match the requested series")
    raw_candles = payload.get("candles")
    if not isinstance(raw_candles, list):
        raise MarketDataError("Candle response did not contain a candle list")
    try:
        candles = tuple(Candle.model_validate(item) for item in raw_candles)
    except (ValueError, TypeError):
        raise MarketDataError("Candle response contained invalid data") from None
    if any(candles[index - 1].time >= candles[index].time for index in range(1, len(candles))):
        raise MarketDataError("Candle times must be strictly increasing and unique")
    return CandleBatch.build(
        instrument=instrument,
        granularity=granularity,
        source=source,
        candles=candles,
    )


def persist_candle_batch(session: Session, batch: CandleBatch) -> int:
    """Upsert normalized candles and save their deterministic dataset manifest."""
    now = datetime.now(UTC)
    for candle in batch.candles:
        session.merge(
            MarketCandleRecord(
                instrument=batch.instrument,
                granularity=batch.granularity,
                candle_time=candle.time,
                source=batch.source,
                alignment_timezone=batch.alignment_timezone,
                bid_open=_price(candle.bid, "open"),
                bid_high=_price(candle.bid, "high"),
                bid_low=_price(candle.bid, "low"),
                bid_close=_price(candle.bid, "close"),
                ask_open=_price(candle.ask, "open"),
                ask_high=_price(candle.ask, "high"),
                ask_low=_price(candle.ask, "low"),
                ask_close=_price(candle.ask, "close"),
                mid_open=_price(candle.mid, "open"),
                mid_high=_price(candle.mid, "high"),
                mid_low=_price(candle.mid, "low"),
                mid_close=_price(candle.mid, "close"),
                volume=candle.volume,
                complete=candle.complete,
                dataset_hash=batch.dataset_hash,
                ingested_at=now,
            )
        )
    start = batch.candles[0].time if batch.candles else None
    end = batch.candles[-1].time if batch.candles else None
    session.merge(
        DatasetManifestRecord(
            dataset_hash=batch.dataset_hash,
            source=batch.source,
            instrument=batch.instrument,
            granularity=batch.granularity,
            candle_count=len(batch.candles),
            start_time=start,
            end_time=end,
            price_components=batch.price_components,
            alignment_timezone=batch.alignment_timezone,
            created_at=now,
        )
    )
    session.commit()
    return len(batch.candles)


def _price(component: object | None, field: str) -> Decimal | None:
    if component is None:
        return None
    return cast(Decimal, getattr(component, field))
