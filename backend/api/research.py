"""Authenticated research API contract; execution is enabled in the worker stage."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal, NoReturn

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Query
from pydantic import BaseModel, ConfigDict, Field

from backend.api.execution import (
    require_owner,
    require_owner_mutation,
    require_recent_owner_mutation,
)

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
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
) -> ResearchJobPage:
    del limit, cursor
    _unavailable()


@router.get(
    "/research/jobs/{job_id}",
    response_model=ResearchJobAccepted,
    dependencies=[Depends(require_owner)],
)
def get_research_job(
    job_id: Annotated[str, Path(min_length=1, max_length=80)],
) -> ResearchJobAccepted:
    del job_id
    _unavailable()


@router.post(
    "/research/jobs/{job_id}/cancel",
    status_code=202,
    response_model=ResearchJobAccepted,
    dependencies=[Depends(require_owner_mutation)],
)
def cancel_research_job(
    job_id: Annotated[str, Path(min_length=1, max_length=80)],
) -> ResearchJobAccepted:
    del job_id
    _unavailable()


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
