"""Regression coverage for persisted research input reconstruction."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.market_data.ingest import MarketDataError, load_candle_batch, persist_candle_batch
from backend.market_data.schemas import Candle, CandleBatch, CandlePrice
from backend.storage.models import DatasetCandleRecord, DatasetManifestRecord


def test_dataset_round_trip_and_corruption() -> None:
    engine = create_engine("sqlite://")
    DatasetManifestRecord.__table__.create(engine)
    DatasetCandleRecord.__table__.create(engine)
    price = CandlePrice(
        open=Decimal("1.10000"),
        high=Decimal("1.10000"),
        low=Decimal("1.10000"),
        close=Decimal("1.10000"),
    )
    batch = CandleBatch.build(
        instrument="EUR_USD",
        granularity="M15",
        source="synthetic_fixture",
        candles=(
            Candle(
                time=datetime(2025, 1, 6, 12, tzinfo=UTC),
                bid=price,
                ask=price,
                mid=price,
                volume=1,
                complete=True,
            ),
        ),
    )
    with Session(engine) as db:
        persist_candle_batch(db, batch)
        assert load_candle_batch(db, batch.dataset_hash) == batch
        row = db.scalars(select(DatasetCandleRecord)).one()
        row.volume += 1
        db.commit()
        with pytest.raises(MarketDataError, match="content verification"):
            load_candle_batch(db, batch.dataset_hash)
    engine.dispose()


def test_price_scale_does_not_change_canonical_representation() -> None:
    short = CandlePrice.model_validate(dict.fromkeys(("o", "h", "l", "c"), "1.10000"))
    padded = CandlePrice.model_validate(dict.fromkeys(("o", "h", "l", "c"), "1.100000000000"))
    assert short.model_dump(mode="json") == padded.model_dump(mode="json")
