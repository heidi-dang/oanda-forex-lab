"""Parse, normalize, and persist bounded candle batches."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.market_data.calendar import (
    BAR_DURATION,
    DEFAULT_MARKET_CALENDAR,
    MarketCalendar,
)
from backend.market_data.schemas import (
    Candle,
    CandleBatch,
    DataSource,
    Granularity,
    InstrumentName,
)
from backend.storage.models import DatasetCandleRecord, DatasetManifestRecord


class MarketDataError(ValueError):
    """Sanitized and validated market-data failure."""


def parse_candle_batch(
    payload: dict[str, Any],
    *,
    instrument: InstrumentName,
    granularity: Granularity,
    source: DataSource,
    calendar: MarketCalendar = DEFAULT_MARKET_CALENDAR,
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
    try:
        return CandleBatch.build(
            instrument=instrument,
            granularity=granularity,
            source=source,
            candles=candles,
            calendar=calendar,
        )
    except ValueError:
        raise MarketDataError("Candle response contained invalid data") from None


def persist_candle_batch(session: Session, batch: CandleBatch) -> int:
    """Persist a content-addressed observation set without replacing older data."""
    if not batch.candles:
        raise MarketDataError("Cannot persist an empty candle dataset")
    now = datetime.now(UTC)
    start = batch.candles[0].time if batch.candles else None
    end = batch.candles[-1].time if batch.candles else None
    quality_flags = _quality_flags(batch)
    quality_status = (
        "partial"
        if quality_flags["incomplete_candle_count"] or batch.price_components != "MBA"
        else "gapped"
        if quality_flags["unplanned_gap_count"]
        else "complete"
    )
    quality_flags_json = json.dumps(
        quality_flags,
        sort_keys=True,
        separators=(",", ":"),
    )
    calendar_definition_json = json.dumps(
        batch.market_calendar.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
    )
    manifest = session.get(DatasetManifestRecord, batch.dataset_hash)
    if manifest is None:
        manifest = DatasetManifestRecord(
            dataset_hash=batch.dataset_hash,
            source=batch.source,
            instrument=batch.instrument,
            granularity=batch.granularity,
            candle_count=len(batch.candles),
            start_time=start,
            end_time=end,
            price_components=batch.price_components,
            alignment_timezone=batch.alignment_timezone,
            quality_status=quality_status,
            quality_flags_json=quality_flags_json,
            calendar_version=batch.calendar_version,
            calendar_definition_json=calendar_definition_json,
            created_at=now,
        )
        session.add(manifest)
        session.flush()
    else:
        expected = (
            batch.source,
            batch.instrument,
            batch.granularity,
            len(batch.candles),
            start,
            end,
            batch.price_components,
            batch.alignment_timezone,
            quality_status,
            quality_flags_json,
            batch.calendar_version,
            calendar_definition_json,
        )
        actual = (
            manifest.source,
            manifest.instrument,
            manifest.granularity,
            manifest.candle_count,
            _normalize_datetime(manifest.start_time),
            _normalize_datetime(manifest.end_time),
            manifest.price_components,
            manifest.alignment_timezone,
            manifest.quality_status,
            manifest.quality_flags_json,
            manifest.calendar_version,
            manifest.calendar_definition_json,
        )
        if actual != expected:
            session.rollback()
            raise MarketDataError("Stored dataset manifest conflicts with its content hash")

    try:
        for candle in batch.candles:
            values = _candle_values(batch.dataset_hash, candle)
            record = session.get(
                DatasetCandleRecord,
                {"dataset_hash": batch.dataset_hash, "candle_time": candle.time},
            )
            if record is None:
                session.add(DatasetCandleRecord(**values))
                continue
            if any(
                (
                    _normalize_datetime(getattr(record, name)) != _normalize_datetime(value)
                    if name == "candle_time"
                    else getattr(record, name) != value
                )
                for name, value in values.items()
            ):
                raise MarketDataError("Stored candle conflicts with its immutable dataset hash")
        session.commit()
    except Exception:
        session.rollback()
        raise
    return len(batch.candles)


def _normalize_datetime(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _quality_flags(batch: CandleBatch) -> dict[str, int | str]:
    incomplete_count = sum(not candle.complete for candle in batch.candles)
    unplanned_gap_count = 0
    scheduled_closure_count = 0
    duration = BAR_DURATION[batch.granularity]
    for previous, current in zip(batch.candles, batch.candles[1:], strict=False):
        if current.time - previous.time == duration:
            continue
        if batch.market_calendar.is_scheduled_closure_gap(
            previous.time,
            current.time,
            batch.granularity,
        ):
            scheduled_closure_count += 1
        else:
            unplanned_gap_count += 1
    return {
        "incomplete_candle_count": incomplete_count,
        "price_components": batch.price_components,
        "scheduled_closure_count": scheduled_closure_count,
        "unplanned_gap_count": unplanned_gap_count,
    }


def _candle_values(dataset_hash: str, candle: Candle) -> dict[str, Any]:
    return {
        "dataset_hash": dataset_hash,
        "candle_time": candle.time,
        "bid_open": _price(candle.bid, "open"),
        "bid_high": _price(candle.bid, "high"),
        "bid_low": _price(candle.bid, "low"),
        "bid_close": _price(candle.bid, "close"),
        "ask_open": _price(candle.ask, "open"),
        "ask_high": _price(candle.ask, "high"),
        "ask_low": _price(candle.ask, "low"),
        "ask_close": _price(candle.ask, "close"),
        "mid_open": _price(candle.mid, "open"),
        "mid_high": _price(candle.mid, "high"),
        "mid_low": _price(candle.mid, "low"),
        "mid_close": _price(candle.mid, "close"),
        "volume": candle.volume,
        "complete": candle.complete,
    }


def _price(component: object | None, field: str) -> Decimal | None:
    if component is None:
        return None
    return cast(Decimal, getattr(component, field))


def load_candle_batch(session: Session, dataset_hash: str) -> CandleBatch:
    """Reconstruct a complete dataset and reject any content-address mismatch."""
    manifest = session.get(DatasetManifestRecord, dataset_hash)
    if manifest is None or manifest.quality_status != "complete":
        raise MarketDataError("Complete dataset manifest unavailable")
    rows = session.scalars(
        select(DatasetCandleRecord)
        .where(DatasetCandleRecord.dataset_hash == dataset_hash)
        .order_by(DatasetCandleRecord.candle_time)
    ).all()
    if len(rows) != manifest.candle_count or not rows:
        raise MarketDataError("Stored dataset candle count mismatch")
    try:
        calendar = MarketCalendar.model_validate_json(manifest.calendar_definition_json)
        candles = []
        for row in rows:
            payload: dict[str, Any] = {
                "time": _normalize_datetime(row.candle_time),
                "volume": row.volume,
                "complete": row.complete,
            }
            for component in ("bid", "ask", "mid"):
                payload[component] = {
                    field: getattr(row, f"{component}_{field}")
                    for field in ("open", "high", "low", "close")
                }
            candles.append(Candle.model_validate(payload))
        batch = CandleBatch.model_validate(
            {
                "instrument": manifest.instrument,
                "granularity": manifest.granularity,
                "source": manifest.source,
                "price_components": manifest.price_components,
                "alignment_timezone": manifest.alignment_timezone,
                "calendar_version": calendar.version,
                "calendar_closures": calendar.closures,
                "candles": tuple(candles),
                "dataset_hash": dataset_hash,
            }
        )
    except (ValueError, TypeError):
        raise MarketDataError("Stored dataset failed content verification") from None
    if (
        batch.calendar_version != manifest.calendar_version
        or batch.candles[0].time != _normalize_datetime(manifest.start_time)
        or batch.candles[-1].time != _normalize_datetime(manifest.end_time)
        or batch.price_components != "MBA"
        or _quality_flags(batch)["incomplete_candle_count"]
        or _quality_flags(batch)["unplanned_gap_count"]
    ):
        raise MarketDataError("Stored dataset failed completeness verification")
    return batch
