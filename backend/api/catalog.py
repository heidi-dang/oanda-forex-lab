"""Owner-authenticated, bounded reads from immutable registries."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from backend.api.auth import get_settings
from backend.api.execution import require_owner
from backend.api.pagination import decode_page_cursor, encode_page_cursor
from backend.core.config import Settings
from backend.storage.database import get_db_session
from backend.storage.models import (
    AuthSession,
    DatasetManifestRecord,
    RiskPolicyVersionRecord,
    StrategyVersionRecord,
)

router = APIRouter(prefix="/api/v1", tags=["catalog"])


def _camel_case(name: str) -> str:
    first, *rest = name.split("_")
    return first + "".join(piece.title() for piece in rest)


class DatasetItem(BaseModel):
    model_config = ConfigDict(alias_generator=lambda name: _camel_case(name), populate_by_name=True)

    dataset_hash: str
    source: str
    instrument: str
    granularity: str
    candle_count: int
    start_time: datetime | None
    end_time: datetime | None
    price_components: str
    quality_status: str
    quality_flags: list[str]
    calendar_version: str
    created_at: datetime


class DatasetPage(BaseModel):
    model_config = DatasetItem.model_config

    mode: Literal["simulation"]
    source: Literal["dataset_registry"]
    as_of: datetime
    items: list[DatasetItem]
    next_cursor: str | None


class VersionItem(BaseModel):
    model_config = DatasetItem.model_config

    id: str
    strategy_id: str
    semantic_version: str
    content_hash: str
    approved: bool
    parameters: dict[str, Any]
    created_at: datetime


class StrategyPage(BaseModel):
    model_config = DatasetItem.model_config

    mode: Literal["simulation"]
    source: Literal["owner_strategy_registry"]
    as_of: datetime
    items: list[VersionItem]
    next_cursor: str | None


class RiskPolicyItem(BaseModel):
    model_config = DatasetItem.model_config

    id: str
    policy_id: str
    semantic_version: str
    content_hash: str
    approved: bool
    policy: dict[str, Any]
    created_at: datetime


class RiskPolicyPage(BaseModel):
    model_config = DatasetItem.model_config

    mode: Literal["simulation"]
    source: Literal["owner_risk_policy_registry"]
    as_of: datetime
    items: list[RiskPolicyItem]
    next_cursor: str | None


def _decoded_object(raw: str, label: str) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        raise HTTPException(
            status_code=503,
            detail=f"{label} registry data is unavailable",
        ) from None
    if not isinstance(value, dict):
        raise HTTPException(status_code=503, detail=f"{label} registry data is unavailable")
    return value


def _dataset_item(row: DatasetManifestRecord) -> DatasetItem:
    try:
        quality_flags = json.loads(row.quality_flags_json)
    except (TypeError, json.JSONDecodeError):
        raise HTTPException(
            status_code=503,
            detail="Dataset registry data is unavailable",
        ) from None
    if not isinstance(quality_flags, list) or any(
        not isinstance(flag, str) for flag in quality_flags
    ):
        raise HTTPException(status_code=503, detail="Dataset registry data is unavailable")
    return DatasetItem(
        dataset_hash=row.dataset_hash,
        source=row.source,
        instrument=row.instrument,
        granularity=row.granularity,
        candle_count=row.candle_count,
        start_time=row.start_time,
        end_time=row.end_time,
        price_components=row.price_components,
        quality_status=row.quality_status,
        quality_flags=quality_flags,
        calendar_version=row.calendar_version,
        created_at=row.created_at,
    )


@router.get("/datasets", response_model=DatasetPage)
def list_datasets(
    owner: Annotated[AuthSession, Depends(require_owner)],
    settings: Annotated[Settings, Depends(get_settings)],
    db: Annotated[Session, Depends(get_db_session)],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
    instrument: Annotated[str | None, Query(min_length=3, max_length=16)] = None,
    granularity: Annotated[str | None, Query(min_length=2, max_length=8)] = None,
) -> DatasetPage:
    filters = {"instrument": instrument, "granularity": granularity}
    position = decode_page_cursor(
        cursor,
        settings=settings,
        scope=owner.owner_key,
        resource="datasets",
        filters=filters,
    )
    statement = select(DatasetManifestRecord)
    if instrument:
        statement = statement.where(DatasetManifestRecord.instrument == instrument)
    if granularity:
        statement = statement.where(DatasetManifestRecord.granularity == granularity)
    if position:
        statement = statement.where(
            or_(
                DatasetManifestRecord.created_at < position.timestamp,
                and_(
                    DatasetManifestRecord.created_at == position.timestamp,
                    DatasetManifestRecord.dataset_hash < position.item_id,
                ),
            )
        )
    rows = db.scalars(
        statement.order_by(
            DatasetManifestRecord.created_at.desc(),
            DatasetManifestRecord.dataset_hash.desc(),
        )
        .limit(limit + 1)
    ).all()
    return DatasetPage(
        mode="simulation",
        source="dataset_registry",
        as_of=datetime.now(UTC),
        items=[_dataset_item(row) for row in rows[:limit]],
        next_cursor=(
            encode_page_cursor(
                settings=settings,
                scope=owner.owner_key,
                resource="datasets",
                filters=filters,
                timestamp=rows[limit - 1].created_at,
                item_id=rows[limit - 1].dataset_hash,
            )
            if len(rows) > limit
            else None
        ),
    )


@router.get(
    "/datasets/{dataset_hash}",
    response_model=DatasetItem,
    dependencies=[Depends(require_owner)],
)
def get_dataset(
    dataset_hash: Annotated[
        str,
        Path(min_length=64, max_length=64, pattern=r"^[a-f0-9]{64}$"),
    ],
    db: Annotated[Session, Depends(get_db_session)],
) -> DatasetItem:
    row = db.get(DatasetManifestRecord, dataset_hash)
    if row is None:
        raise HTTPException(status_code=404, detail="Dataset version was not found")
    return _dataset_item(row)


@router.get("/strategies", response_model=StrategyPage)
def list_strategies(
    owner: Annotated[AuthSession, Depends(require_owner)],
    settings: Annotated[Settings, Depends(get_settings)],
    db: Annotated[Session, Depends(get_db_session)],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
) -> StrategyPage:
    position = decode_page_cursor(
        cursor,
        settings=settings,
        scope=owner.owner_key,
        resource="strategies",
        filters={},
    )
    statement = select(StrategyVersionRecord).where(
        StrategyVersionRecord.owner_key == owner.owner_key,
        StrategyVersionRecord.approved.is_(True),
    )
    if position:
        statement = statement.where(
            or_(
                StrategyVersionRecord.created_at < position.timestamp,
                and_(
                    StrategyVersionRecord.created_at == position.timestamp,
                    StrategyVersionRecord.id < position.item_id,
                ),
            )
        )
    rows = db.scalars(
        statement.order_by(StrategyVersionRecord.created_at.desc(), StrategyVersionRecord.id.desc())
        .limit(limit + 1)
    ).all()
    return StrategyPage(
        mode="simulation",
        source="owner_strategy_registry",
        as_of=datetime.now(UTC),
        items=[
            VersionItem(
                id=row.id,
                strategy_id=row.strategy_id,
                semantic_version=row.semantic_version,
                content_hash=row.content_hash,
                approved=row.approved,
                parameters=_decoded_object(row.parameters_json, "Strategy"),
                created_at=row.created_at,
            )
            for row in rows[:limit]
        ],
        next_cursor=(
            encode_page_cursor(
                settings=settings,
                scope=owner.owner_key,
                resource="strategies",
                filters={},
                timestamp=rows[limit - 1].created_at,
                item_id=rows[limit - 1].id,
            )
            if len(rows) > limit
            else None
        ),
    )


@router.get(
    "/risk-policies",
    response_model=RiskPolicyPage,
)
def list_risk_policies(
    owner: Annotated[AuthSession, Depends(require_owner)],
    settings: Annotated[Settings, Depends(get_settings)],
    db: Annotated[Session, Depends(get_db_session)],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
) -> RiskPolicyPage:
    position = decode_page_cursor(
        cursor,
        settings=settings,
        scope=owner.owner_key,
        resource="risk-policies",
        filters={},
    )
    statement = select(RiskPolicyVersionRecord).where(
        RiskPolicyVersionRecord.owner_key == owner.owner_key,
        RiskPolicyVersionRecord.approved.is_(True),
    )
    if position:
        statement = statement.where(
            or_(
                RiskPolicyVersionRecord.created_at < position.timestamp,
                and_(
                    RiskPolicyVersionRecord.created_at == position.timestamp,
                    RiskPolicyVersionRecord.id < position.item_id,
                ),
            )
        )
    rows = db.scalars(
        statement.order_by(
            RiskPolicyVersionRecord.created_at.desc(),
            RiskPolicyVersionRecord.id.desc(),
        )
        .limit(limit + 1)
    ).all()
    return RiskPolicyPage(
        mode="simulation",
        source="owner_risk_policy_registry",
        as_of=datetime.now(UTC),
        items=[
            RiskPolicyItem(
                id=row.id,
                policy_id=row.policy_id,
                semantic_version=row.semantic_version,
                content_hash=row.content_hash,
                approved=row.approved,
                policy=_decoded_object(row.policy_json, "Risk policy"),
                created_at=row.created_at,
            )
            for row in rows[:limit]
        ],
        next_cursor=(
            encode_page_cursor(
                settings=settings,
                scope=owner.owner_key,
                resource="risk-policies",
                filters={},
                timestamp=rows[limit - 1].created_at,
                item_id=rows[limit - 1].id,
            )
            if len(rows) > limit
            else None
        ),
    )
