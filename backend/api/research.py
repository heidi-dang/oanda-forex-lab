"""Authenticated research API contract; execution is enabled in the worker stage."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha256
from typing import Annotated, Any, Literal, NoReturn, cast

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Query, Request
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
from backend.backtesting.experiments import (
    ExperimentStateError,
    RecentOwnerAuthorization,
    freeze_experiment,
    release_holdout,
)
from backend.backtesting.exports import export_backtest_report
from backend.backtesting.inputs import build_strategy
from backend.backtesting.jobs import (
    JobConflict,
    JobLimit,
    cancel,
    enqueue,
    ensure_owner_capacity,
    existing_for_key,
)
from backend.backtesting.runner import BacktestReport, BacktestRequest
from backend.backtesting.service import create_backtest_experiment
from backend.core.config import Settings
from backend.domain.instruments import InstrumentSpec
from backend.market_data.ingest import MarketDataError, load_candle_batch
from backend.risk.engine import RiskPolicy
from backend.simulation.engine import SimulationCosts, conversion_rate_at
from backend.storage.database import get_db_session
from backend.storage.models import (
    AuthSession,
    DatasetManifestRecord,
    ResearchExperimentRecord,
    ResearchJobRecord,
    ResearchReportRecord,
    RiskPolicyVersionRecord,
    StrategyVersionRecord,
)
from backend.workers.health import simulation_worker_status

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
    starting_balance: Decimal = Field(gt=0, allow_inf_nan=False)
    gap_stress_price_buffer: Decimal = Field(gt=0, allow_inf_nan=False)
    instrument_spec: InstrumentSpec
    simulation_costs: SimulationCosts


class ResearchJobAccepted(BaseModel):
    model_config = ConfigDict(alias_generator=_camel_case, populate_by_name=True)

    job_id: str
    experiment_id: str
    experiment_version: int = Field(ge=1)
    report_id: str | None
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
    report: dict[str, Any]


class ResearchExport(BaseModel):
    model_config = ConfigDict(alias_generator=_camel_case, populate_by_name=True)

    export_id: str
    kind: Literal["manifest", "metrics", "trades", "equity", "csv"]
    content_type: str
    artifact_hash: str
    created_at: datetime
    content: str


class FreezeExperimentInput(BaseModel):
    model_config = ConfigDict(alias_generator=_camel_case, populate_by_name=True, extra="forbid")

    expected_version: int = Field(ge=1)


class ResearchExperimentStatus(BaseModel):
    model_config = ConfigDict(alias_generator=_camel_case, populate_by_name=True)

    experiment_id: str
    state: Literal["development", "frozen", "released", "retired"]
    version: int
    trial_count: int
    frozen_at: datetime | None
    holdout_released_at: datetime | None


def _job_item(
    row: ResearchJobRecord, *, experiment_version: int, report_id: str | None
) -> ResearchJobAccepted:
    state = "running" if row.state == "cancel_requested" else row.state
    if state not in ("queued", "running", "succeeded", "failed", "cancelled"):
        raise ValueError("Invalid persisted research job state")
    return ResearchJobAccepted(
        job_id=row.id,
        experiment_id=row.experiment_id,
        experiment_version=experiment_version,
        report_id=report_id,
        state=cast(Literal["queued", "running", "succeeded", "failed", "cancelled"], state),
        progress=row.progress,
        stage=row.stage,
        created_at=row.created_at,
        updated_at=row.updated_at,
        cancel_requested=row.cancel_requested_at is not None,
        error_code=row.error_code,
    )


def _job_item_from_db(db: Session, row: ResearchJobRecord) -> ResearchJobAccepted:
    experiment_version = db.scalar(
        select(ResearchExperimentRecord.version).where(
            ResearchExperimentRecord.id == row.experiment_id,
            ResearchExperimentRecord.owner_key == row.owner_key,
        )
    )
    if experiment_version is None:
        raise ValueError("Research job has no scoped experiment")
    report_id = db.scalar(
        select(ResearchReportRecord.id).where(
            ResearchReportRecord.job_id == row.id,
            ResearchReportRecord.owner_key == row.owner_key,
            ResearchReportRecord.execution_mode == row.execution_mode,
        )
    )
    return _job_item(row, experiment_version=experiment_version, report_id=report_id)


def _unavailable() -> NoReturn:
    raise HTTPException(status_code=503, detail="Research worker is unavailable")


def _experiment_status(row: ResearchExperimentRecord) -> ResearchExperimentStatus:
    return ResearchExperimentStatus(
        experiment_id=row.id,
        state=cast(
            Literal["development", "frozen", "released", "retired"],
            row.state,
        ),
        version=row.version,
        trial_count=row.trial_count,
        frozen_at=row.frozen_at,
        holdout_released_at=row.holdout_released_at,
    )


def _visible_metrics(report: dict[str, Any]) -> dict[str, str | None]:
    visible: dict[str, str | None] = {}
    for split in report.get("split_reports", []):
        if not isinstance(split, dict) or not split.get("visible"):
            continue
        window = split.get("window", {})
        split_name = str(window.get("name", "visible")) if isinstance(window, dict) else "visible"
        for case in split.get("cases", []):
            if not isinstance(case, dict):
                continue
            scenario = case.get("scenario", {})
            scenario_name = (
                str(scenario.get("name", "base")) if isinstance(scenario, dict) else "base"
            )
            metrics = case.get("strategy_metrics", {})
            if not isinstance(metrics, dict):
                continue
            prefix = f"{split_name}.{scenario_name}"
            for field in ("net_return_fraction", "trade_count", "maximum_drawdown_fraction"):
                value = metrics.get(field)
                visible[f"{prefix}.{field}"] = None if value is None else str(value)
    return visible


def _report_record(
    db: Session, *, owner_key: str, report_id: str
) -> tuple[ResearchReportRecord, BacktestReport]:
    row = db.scalar(
        select(ResearchReportRecord).where(
            ResearchReportRecord.id == report_id,
            ResearchReportRecord.owner_key == owner_key,
            ResearchReportRecord.execution_mode == "simulation",
        )
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Research report not found")
    if sha256(row.metrics_json.encode()).hexdigest() != row.artifact_hash:
        raise HTTPException(
            status_code=503,
            detail="Research artifact failed integrity verification",
        )
    try:
        report = BacktestReport.model_validate_json(row.metrics_json)
    except ValueError:
        raise HTTPException(status_code=503, detail="Research artifact is unavailable") from None
    if report.holdout_disclosure != "sealed" or report.manifest.holdout_inspected:
        raise HTTPException(status_code=503, detail="Research artifact failed seal verification")
    if any(not split.visible and split.cases for split in report.split_reports):
        raise HTTPException(status_code=503, detail="Research artifact failed seal verification")
    return row, report


@router.post(
    "/research/jobs",
    status_code=202,
    response_model=ResearchJobAccepted,
    dependencies=[Depends(require_owner_mutation)],
)
def create_research_job(
    payload: ResearchJobCreate,
    idempotency_key: Annotated[
        str,
        Header(alias="Idempotency-Key", min_length=1, max_length=128),
    ],
    http_request: Request,
    owner: Annotated[AuthSession, Depends(require_owner_mutation)],
    db: Annotated[Session, Depends(get_db_session)],
) -> ResearchJobAccepted:
    serialized = json.dumps(
        payload.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )
    request_hash = sha256(serialized.encode()).hexdigest()
    try:
        existing = existing_for_key(
            db,
            owner=owner.owner_key,
            key=idempotency_key,
            request_hash=request_hash,
        )
    except JobConflict:
        raise HTTPException(status_code=409, detail="Idempotency key conflict") from None
    if existing is not None:
        return _job_item_from_db(db, existing)

    try:
        ensure_owner_capacity(db, owner=owner.owner_key)
    except JobLimit:
        raise HTTPException(status_code=429, detail="Research job limit reached") from None
    settings: Settings = http_request.app.state.settings
    if settings.app_env != "test":
        research_ready, _paper_ready = simulation_worker_status(
            settings, http_request.app.state.database_engine
        )
        if not research_ready:
            _unavailable()
    manifest = db.get(DatasetManifestRecord, payload.dataset_hash)
    if manifest is None or manifest.quality_status != "complete":
        raise HTTPException(status_code=404, detail="Validated dataset not found")
    maximum_candles = BacktestRequest.model_fields["maximum_candles"].default
    if manifest.candle_count > maximum_candles:
        raise HTTPException(status_code=422, detail="Dataset exceeds the research candle limit")
    strategy_record = db.scalar(
        select(StrategyVersionRecord).where(
            StrategyVersionRecord.id == payload.strategy_version_id,
            StrategyVersionRecord.owner_key == owner.owner_key,
            StrategyVersionRecord.approved.is_(True),
        )
    )
    policy_record = db.scalar(
        select(RiskPolicyVersionRecord).where(
            RiskPolicyVersionRecord.id == payload.risk_policy_version_id,
            RiskPolicyVersionRecord.owner_key == owner.owner_key,
            RiskPolicyVersionRecord.approved.is_(True),
        )
    )
    if strategy_record is None or policy_record is None:
        raise HTTPException(status_code=404, detail="Approved strategy or risk policy not found")
    try:
        batch = load_candle_batch(db, payload.dataset_hash)
        strategy = build_strategy(strategy_record)
        risk_policy = RiskPolicy.model_validate_json(policy_record.policy_json)
        if (
            risk_policy.version != policy_record.semantic_version
            or risk_policy.policy_hash != policy_record.content_hash
        ):
            raise ValueError("Risk policy content hash does not match")
        if payload.instrument_spec.name != batch.instrument:
            raise ValueError("Instrument metadata does not match dataset")
        conversion_rate_at(payload.simulation_costs, batch.candles[0].time)
        backtest_request = BacktestRequest(
            starting_balance=payload.starting_balance,
            risk_policy=risk_policy,
            gap_stress_price_buffer=payload.gap_stress_price_buffer,
        )
        experiment = create_backtest_experiment(
            db,
            owner_key=owner.owner_key,
            batch=batch,
            strategy=strategy,
            instrument_spec=payload.instrument_spec,
            costs=payload.simulation_costs,
            request=backtest_request,
        )
        job = enqueue(
            db,
            owner=owner.owner_key,
            experiment_id=experiment.id,
            key=idempotency_key,
            request_hash=request_hash,
        )
    except JobLimit:
        raise HTTPException(status_code=429, detail="Research job limit reached") from None
    except JobConflict:
        raise HTTPException(status_code=409, detail="Idempotency key conflict") from None
    except MarketDataError:
        raise HTTPException(status_code=422, detail="Validated dataset is unavailable") from None
    except ExperimentStateError:
        raise HTTPException(
            status_code=409,
            detail="Research inputs changed; reload and retry",
        ) from None
    except (ValueError, TypeError):
        raise HTTPException(status_code=422, detail="Research inputs are invalid") from None
    return _job_item_from_db(db, job)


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
    experiment_ids = {row.experiment_id for row in page}
    job_ids = {row.id for row in page}
    experiment_versions = (
        dict(
            db.execute(
                select(ResearchExperimentRecord.id, ResearchExperimentRecord.version).where(
                    ResearchExperimentRecord.id.in_(experiment_ids),
                    ResearchExperimentRecord.owner_key == owner.owner_key,
                )
            ).all()
        )
        if experiment_ids
        else {}
    )
    report_ids = (
        dict(
            db.execute(
                select(ResearchReportRecord.job_id, ResearchReportRecord.id).where(
                    ResearchReportRecord.job_id.in_(job_ids),
                    ResearchReportRecord.owner_key == owner.owner_key,
                    ResearchReportRecord.execution_mode == "simulation",
                )
            ).all()
        )
        if job_ids
        else {}
    )
    if any(row.experiment_id not in experiment_versions for row in page):
        raise ValueError("Research job has no scoped experiment")
    return ResearchJobPage(
        mode="simulation",
        source="research_jobs",
        as_of=datetime.now(UTC),
        items=[
            _job_item(
                row,
                experiment_version=experiment_versions[row.experiment_id],
                report_id=report_ids.get(row.id),
            )
            for row in page
        ],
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
    return _job_item_from_db(db, row)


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
    return _job_item_from_db(db, row)


@router.post(
    "/research/experiments/{experiment_id}/freeze",
    response_model=ResearchExperimentStatus,
    dependencies=[Depends(require_recent_owner_mutation)],
)
def freeze_research_experiment(
    experiment_id: Annotated[str, Path(min_length=1, max_length=80)],
    payload: FreezeExperimentInput,
    owner: Annotated[AuthSession, Depends(require_recent_owner_mutation)],
    db: Annotated[Session, Depends(get_db_session)],
) -> ResearchExperimentStatus:
    try:
        row = freeze_experiment(
            db,
            experiment_id=experiment_id,
            owner_key=owner.owner_key,
            expected_version=payload.expected_version,
        )
    except ExperimentStateError:
        raise HTTPException(
            status_code=409,
            detail="Experiment cannot be frozen in its current state",
        ) from None
    return _experiment_status(row)


@router.post(
    "/research/experiments/{experiment_id}/release",
    response_model=ResearchExperimentStatus,
    dependencies=[Depends(require_recent_owner_mutation)],
)
def release_research_experiment(
    experiment_id: Annotated[str, Path(min_length=1, max_length=80)],
    owner: Annotated[AuthSession, Depends(require_recent_owner_mutation)],
    db: Annotated[Session, Depends(get_db_session)],
) -> ResearchExperimentStatus:
    try:
        release_holdout(
            db,
            experiment_id=experiment_id,
            authorization=RecentOwnerAuthorization(
                owner_key=owner.owner_key,
                auth_session_id=owner.id,
                authenticated_at=(
                    owner.created_at.replace(tzinfo=UTC)
                    if owner.created_at.tzinfo is None
                    else owner.created_at
                ),
            ),
        )
        row = db.scalar(
            select(ResearchExperimentRecord).where(
                ResearchExperimentRecord.id == experiment_id,
                ResearchExperimentRecord.owner_key == owner.owner_key,
            )
        )
    except ExperimentStateError:
        raise HTTPException(
            status_code=409,
            detail="Experiment holdout cannot be released",
        ) from None
    if row is None:
        raise HTTPException(status_code=404, detail="Experiment not found")
    return _experiment_status(row)


@router.get(
    "/research/reports/{report_id}",
    response_model=ResearchReport,
    dependencies=[Depends(require_owner)],
)
def get_research_report(
    report_id: Annotated[str, Path(min_length=1, max_length=80)],
    owner: Annotated[AuthSession, Depends(require_owner)],
    db: Annotated[Session, Depends(get_db_session)],
) -> ResearchReport:
    row, report = _report_record(db, owner_key=owner.owner_key, report_id=report_id)
    artifact = report.model_dump(mode="json")
    return ResearchReport(
        report_id=row.id,
        job_id=row.job_id,
        manifest_hash=row.manifest_hash,
        artifact_hash=row.artifact_hash,
        seal_state="sealed",
        visible_metrics=_visible_metrics(artifact),
        created_at=row.created_at,
        report=artifact,
    )


@router.get(
    "/exports/{kind}/{report_id}",
    response_model=ResearchExport,
    dependencies=[Depends(require_owner)],
)
def get_research_export(
    kind: Literal["manifest", "metrics", "trades", "equity", "csv"],
    report_id: Annotated[str, Path(min_length=1, max_length=80)],
    owner: Annotated[AuthSession, Depends(require_owner)],
    db: Annotated[Session, Depends(get_db_session)],
) -> ResearchExport:
    row, report = _report_record(db, owner_key=owner.owner_key, report_id=report_id)
    export = export_backtest_report(report)
    if kind == "manifest":
        content, content_type = export.manifest_json, "application/json"
    elif kind == "metrics":
        content, content_type = export.metrics_csv, "text/csv"
    elif kind == "trades":
        content, content_type = export.trades_csv, "text/csv"
    elif kind == "equity":
        content, content_type = export.equity_curve_csv, "text/csv"
    else:
        content = json.dumps(
            {
                "manifest.json": export.manifest_json,
                "metrics.csv": export.metrics_csv,
                "trades.csv": export.trades_csv,
                "equity.csv": export.equity_curve_csv,
                "rejections.csv": export.rejections_csv,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        content_type = "application/json"
    artifact_hash = sha256(content.encode()).hexdigest()
    return ResearchExport(
        export_id=sha256(f"{row.id}:{kind}:{artifact_hash}".encode()).hexdigest(),
        kind=kind,
        content_type=content_type,
        artifact_hash=artifact_hash,
        created_at=row.created_at,
        content=content,
    )
