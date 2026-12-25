"""Authenticated research API contract; execution is enabled in the worker stage."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Literal, NoReturn, cast

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from backend.api.auth import get_settings
from backend.api.execution import (
    require_owner,
    require_owner_mutation,
    require_recent_owner_mutation,
)
from backend.api.pagination import decode_page_cursor, encode_page_cursor
from backend.backtesting.jobs import cancel
from backend.core.config import Settings
from backend.storage.database import get_db_session
from backend.storage.models import AuthSession, ResearchJobRecord

router = APIRouter(prefix="/api/v1", tags=["research"])


def _camel_case(name: str) -> str:
    first, *rest = name.split("_")
    return first + "".join(piece.title() for piece in rest)


class ResearchJobCreate(BaseModel):
    model_config = ConfigDict(
        alias_generator=_camel_case,
        populate_by_name=True,
        extra="forbid",
        frozen=True,
    )

    dataset_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    strategy_version_id: str = Field(min_length=1, max_length=80)
    risk_policy_version_id: str = Field(min_length=1, max_length=80)
    cost_profile: Literal["standard", "stress_1_5x", "stress_2x"]


class ResearchJobAccepted(BaseModel):
    model_config = ConfigDict(alias_generator=_camel_case, populate_by_name=True)

    job_id: str
    experiment_id: str
    state: Literal["queued", "running", "succeeded", "failed", "cancelled"]
    progress: int = Field(ge=0, le=100)
    stage: str
    created_at: datetime
    updated_at: datetime
    cancel_requested: bool
    error_code: str | None


class ResearchJobPage(BaseModel):
    model_config = ConfigDict(alias_generator=_camel_case, populate_by_name=True)

    mode: Literal["simulation"]
    source: Literal["research_jobs"]
    as_of: datetime
    items: list[ResearchJobAccepted]
    next_cursor: str | None


class ResearchReport(BaseModel):
    model_config = ConfigDict(alias_generator=_camel_case, populate_by_name=True)

    report_id: str
    job_id: str
    manifest_hash: str
    artifact_hash: str
    seal_state: Literal["sealed", "released"]
    visible_metrics: dict[str, str | None]
    created_at: datetime


class ResearchExport(BaseModel):
    model_config = ConfigDict(alias_generator=_camel_case, populate_by_name=True)

    export_id: str
    kind: Literal["manifest", "metrics", "trades", "equity", "csv"]
    content_type: str
    artifact_hash: str
    created_at: datetime


def _job_item(row: ResearchJobRecord) -> ResearchJobAccepted:
    state = "running" if row.state == "cancel_requested" else row.state
    if state not in ("queued", "running", "succeeded", "failed", "cancelled"):
        raise ValueError("Invalid persisted research job state")
    return ResearchJobAccepted(
        job_id=row.id,
        experiment_id=row.experiment_id,
        state=cast(Literal["queued", "running", "succeeded", "failed", "cancelled"], state),
        progress=row.progress,
        stage=row.stage,
        created_at=row.created_at,
        updated_at=row.updated_at,
        cancel_requested=row.cancel_requested_at is not None,
        error_code=row.error_code,
    )


def _unavailable() -> NoReturn:
    raise HTTPException(status_code=503, detail="Research worker is unavailable")


@router.post(
    "/research/jobs",
    status_code=202,
    response_model=ResearchJobAccepted,
    dependencies=[Depends(require_owner_mutation)],
)
def create_research_job(
    request: ResearchJobCreate,
    idempotency_key: Annotated[
        str,
        Header(alias="Idempotency-Key", min_length=1, max_length=128),
    ],
) -> ResearchJobAccepted:
    del request, idempotency_key
    _unavailable()


@router.get("/research/jobs", response_model=ResearchJobPage, dependencies=[Depends(require_owner)])
def list_research_jobs(
    owner: Annotated[AuthSession, Depends(require_owner)],
    settings: Annotated[Settings, Depends(get_settings)],
    db: Annotated[Session, Depends(get_db_session)],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
) -> ResearchJobPage:
    filters: dict[str, object] = {}
    position = decode_page_cursor(
        cursor=cursor,
        settings=settings,
        scope=owner.owner_key,
        resource="research_jobs",
        filters=filters,
    )
    query = select(ResearchJobRecord).where(
        ResearchJobRecord.owner_key == owner.owner_key,
        ResearchJobRecord.execution_mode == "simulation",
    )
    if position is not None:
        query = query.where(
            or_(
                ResearchJobRecord.created_at < position.timestamp,
                and_(
                    ResearchJobRecord.created_at == position.timestamp,
                    ResearchJobRecord.id < position.item_id,
                ),
            )
        )
    rows = list(
        db.scalars(
            query.order_by(ResearchJobRecord.created_at.desc(), ResearchJobRecord.id.desc()).limit(
                limit + 1
            )
        )
    )
    page = rows[:limit]
    return ResearchJobPage(
        mode="simulation",
        source="research_jobs",
        as_of=datetime.now(UTC),
        items=[_job_item(row) for row in page],
        next_cursor=(
            encode_page_cursor(
                settings=settings,
                scope=owner.owner_key,
                resource="research_jobs",
                filters=filters,
                timestamp=page[-1].created_at,
                item_id=page[-1].id,
            )
            if len(rows) > limit
            else None
        ),
    )


@router.get(
    "/research/jobs/{job_id}",
    response_model=ResearchJobAccepted,
    dependencies=[Depends(require_owner)],
)
def get_research_job(
    job_id: Annotated[str, Path(min_length=1, max_length=80)],
    owner: Annotated[AuthSession, Depends(require_owner)],
    db: Annotated[Session, Depends(get_db_session)],
) -> ResearchJobAccepted:
    row = db.scalar(
        select(ResearchJobRecord).where(
            ResearchJobRecord.id == job_id,
            ResearchJobRecord.owner_key == owner.owner_key,
            ResearchJobRecord.execution_mode == "simulation",
        )
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Research job not found")
    return _job_item(row)


@router.post(
    "/research/jobs/{job_id}/cancel",
    status_code=202,
    response_model=ResearchJobAccepted,
    dependencies=[Depends(require_owner_mutation)],
)
def cancel_research_job(
    job_id: Annotated[str, Path(min_length=1, max_length=80)],
    owner: Annotated[AuthSession, Depends(require_owner_mutation)],
    db: Annotated[Session, Depends(get_db_session)],
) -> ResearchJobAccepted:
    row = cancel(db, owner=owner.owner_key, job_id=job_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Research job not found")
    return _job_item(row)


@router.post(
    "/research/experiments/{experiment_id}/freeze",
    response_model=ResearchJobAccepted,
    dependencies=[Depends(require_recent_owner_mutation)],
)
def freeze_research_experiment(
    experiment_id: Annotated[str, Path(min_length=1, max_length=80)],
) -> ResearchJobAccepted:
    del experiment_id
    _unavailable()


@router.post(
    "/research/experiments/{experiment_id}/release",
    response_model=ResearchJobAccepted,
    dependencies=[Depends(require_recent_owner_mutation)],
)
def release_research_experiment(
    experiment_id: Annotated[str, Path(min_length=1, max_length=80)],
) -> ResearchJobAccepted:
    del experiment_id
    _unavailable()


@router.get(
    "/research/reports/{report_id}",
    response_model=ResearchReport,
    dependencies=[Depends(require_owner)],
)
def get_research_report(
    report_id: Annotated[str, Path(min_length=1, max_length=80)],
) -> ResearchReport:
    del report_id
    _unavailable()


@router.get(
    "/exports/{kind}",
    response_model=ResearchExport,
    dependencies=[Depends(require_owner)],
)
def get_research_export(
    kind: Literal["manifest", "metrics", "trades", "equity", "csv"],
) -> ResearchExport:
    del kind
    _unavailable()
