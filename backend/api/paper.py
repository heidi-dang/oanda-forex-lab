"""Local-paper API contract; portfolio execution is enabled in the worker stage."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Annotated, Literal, cast

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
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
from backend.core.config import Settings
from backend.paper.service import (
    PaperConflict,
    PaperNotFound,
    PaperStateError,
    paper_portfolio_events,
)
from backend.paper.service import create_paper_portfolio as create_portfolio
from backend.paper.service import pause_paper_portfolio as pause_portfolio
from backend.paper.service import start_paper_portfolio as start_portfolio
from backend.storage.database import get_db_session
from backend.storage.models import (
    AuthSession,
    PaperAuditEventRecord,
    PaperEquitySnapshotRecord,
    PaperLedgerEventRecord,
    PaperPortfolioRecord,
    PaperRiskDecisionRecord,
)
from backend.workers.health import simulation_worker_status

router = APIRouter(prefix="/api/v1/paper", tags=["paper"])


def _camel_case(name: str) -> str:
    first, *rest = name.split("_")
    return first + "".join(piece.title() for piece in rest)


class PaperPortfolioCreate(BaseModel):
    model_config = ConfigDict(
        alias_generator=_camel_case,
        populate_by_name=True,
        extra="forbid",
        frozen=True,
    )

    name: str = Field(min_length=1, max_length=64)
    report_id: str = Field(min_length=1, max_length=80)
    window_name: str = Field(min_length=1, max_length=80)
    scenario_name: str = Field(min_length=1, max_length=80)


class PaperPortfolio(BaseModel):
    model_config = ConfigDict(alias_generator=_camel_case, populate_by_name=True)

    portfolio_id: str
    name: str
    mode: Literal["simulation"]
    source: Literal["local_paper"]
    liquidity_observed: Literal[False]
    currency: str
    initial_balance: str
    state: Literal["paused", "running", "fault"]
    generation: int
    dataset_hash: str
    strategy_version_id: str
    risk_policy_version_id: str
    research_report_id: str | None
    case_key: str
    last_event_seq: int
    replay_event_count: int
    replay_complete: bool
    latest_balance: str | None
    latest_nav: str | None
    last_mark_at: datetime | None
    created_at: datetime
    updated_at: datetime


class PaperPortfolioPage(BaseModel):
    model_config = ConfigDict(alias_generator=_camel_case, populate_by_name=True)

    mode: Literal["simulation"]
    source: Literal["local_paper"]
    as_of: datetime
    items: list[PaperPortfolio]
    next_cursor: str | None


class PaperEventItem(BaseModel):
    model_config = ConfigDict(alias_generator=_camel_case, populate_by_name=True)

    event_id: str
    sequence: int
    mode: Literal["simulation"]
    source: Literal["backtest_report_replay"]
    liquidity_observed: Literal[False]
    event_type: Literal[
        "intent",
        "fill",
        "fee",
        "financing",
        "external_flow",
        "mark",
        "risk_breach",
    ]
    decision_id: str | None
    risk_decision: Literal["approved", "rejected", "risk_reducing"] | None
    risk_reason_codes: list[str]
    instrument: str | None
    signed_units: str | None
    price: str | None
    fee: str | None
    financing: str | None
    currency: str
    observed_at: datetime
    payload_hash: str


class PaperEventPage(BaseModel):
    model_config = ConfigDict(alias_generator=_camel_case, populate_by_name=True)

    mode: Literal["simulation"]
    source: Literal["local_paper"]
    portfolio_id: str
    items: list[PaperEventItem]
    next_before_sequence: int | None


class PaperAuditItem(BaseModel):
    model_config = ConfigDict(alias_generator=_camel_case, populate_by_name=True)

    audit_id: str
    source: Literal["local_paper"]
    generation: int
    event_type: Literal["created", "started", "paused", "replay_completed", "replay_fault"]
    request_id: str
    created_at: datetime


class PaperAuditPage(BaseModel):
    model_config = ConfigDict(alias_generator=_camel_case, populate_by_name=True)

    mode: Literal["simulation"]
    source: Literal["local_paper"]
    portfolio_id: str
    as_of: datetime
    items: list[PaperAuditItem]
    next_cursor: str | None


def _portfolio_view(
    db: Session,
    row: PaperPortfolioRecord,
) -> PaperPortfolio:
    latest = db.scalar(
        select(PaperEquitySnapshotRecord)
        .where(
            PaperEquitySnapshotRecord.portfolio_id == row.id,
            PaperEquitySnapshotRecord.owner_key == row.owner_key,
            PaperEquitySnapshotRecord.execution_mode == "simulation",
        )
        .order_by(PaperEquitySnapshotRecord.event_seq.desc())
        .limit(1)
    )
    state = row.state
    if state not in ("paused", "running", "fault"):
        raise ValueError("Invalid persisted paper portfolio state")
    return PaperPortfolio(
        portfolio_id=row.id,
        name=row.portfolio_key,
        mode="simulation",
        source="local_paper",
        liquidity_observed=False,
        currency=row.currency,
        initial_balance=str(row.initial_balance),
        state=cast(Literal["paused", "running", "fault"], state),
        generation=row.generation,
        dataset_hash=row.dataset_hash,
        strategy_version_id=row.strategy_version_id,
        risk_policy_version_id=row.risk_policy_version_id,
        research_report_id=row.research_report_id,
        case_key=row.case_key,
        last_event_seq=row.last_event_seq,
        replay_event_count=row.replay_event_count,
        replay_complete=row.last_event_seq >= row.replay_event_count,
        latest_balance=None if latest is None else str(latest.balance),
        latest_nav=None if latest is None else str(latest.nav),
        last_mark_at=None if latest is None else latest.captured_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


@router.post(
    "/portfolios",
    status_code=201,
    response_model=PaperPortfolio,
    dependencies=[Depends(require_owner_mutation)],
)
def create_paper_portfolio(
    payload: PaperPortfolioCreate,
    http_request: Request,
    owner: Annotated[AuthSession, Depends(require_owner_mutation)],
    db: Annotated[Session, Depends(get_db_session)],
) -> PaperPortfolio:
    try:
        row = create_portfolio(
            db,
            owner_key=owner.owner_key,
            name=payload.name,
            report_id=payload.report_id,
            window_name=payload.window_name,
            scenario_name=payload.scenario_name,
            request_id=getattr(http_request.state, "request_id", None),
        )
    except PaperNotFound:
        raise HTTPException(status_code=404, detail="Sealed research source not found") from None
    except PaperConflict:
        raise HTTPException(status_code=409, detail="Paper portfolio name already exists") from None
    except PaperStateError:
        raise HTTPException(status_code=422, detail="Paper replay inputs are invalid") from None
    return _portfolio_view(db, row)


@router.get("/portfolios", response_model=PaperPortfolioPage, dependencies=[Depends(require_owner)])
def list_paper_portfolios(
    owner: Annotated[AuthSession, Depends(require_owner)],
    settings: Annotated[Settings, Depends(get_settings)],
    db: Annotated[Session, Depends(get_db_session)],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
) -> PaperPortfolioPage:
    filters: dict[str, object] = {}
    position = decode_page_cursor(
        cursor=cursor,
        settings=settings,
        scope=owner.owner_key,
        resource="paper_portfolios",
        filters=filters,
    )
    query = select(PaperPortfolioRecord).where(
        PaperPortfolioRecord.owner_key == owner.owner_key,
        PaperPortfolioRecord.execution_mode == "simulation",
    )
    if position is not None:
        query = query.where(
            or_(
                PaperPortfolioRecord.created_at < position.timestamp,
                and_(
                    PaperPortfolioRecord.created_at == position.timestamp,
                    PaperPortfolioRecord.id < position.item_id,
                ),
            )
        )
    rows = list(
        db.scalars(
            query.order_by(
                PaperPortfolioRecord.created_at.desc(), PaperPortfolioRecord.id.desc()
            ).limit(limit + 1)
        ).all()
    )
    page = rows[:limit]
    return PaperPortfolioPage(
        mode="simulation",
        source="local_paper",
        as_of=datetime.now(UTC),
        items=[_portfolio_view(db, row) for row in page],
        next_cursor=(
            encode_page_cursor(
                settings=settings,
                scope=owner.owner_key,
                resource="paper_portfolios",
                filters=filters,
                timestamp=page[-1].created_at,
                item_id=page[-1].id,
            )
            if len(rows) > limit
            else None
        ),
    )


@router.get(
    "/portfolios/{portfolio_id}",
    response_model=PaperPortfolio,
    dependencies=[Depends(require_owner)],
)
def get_paper_portfolio(
    portfolio_id: Annotated[str, Path(min_length=1, max_length=80)],
    owner: Annotated[AuthSession, Depends(require_owner)],
    db: Annotated[Session, Depends(get_db_session)],
) -> PaperPortfolio:
    row = db.scalar(
        select(PaperPortfolioRecord).where(
            PaperPortfolioRecord.id == portfolio_id,
            PaperPortfolioRecord.owner_key == owner.owner_key,
            PaperPortfolioRecord.execution_mode == "simulation",
        )
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Paper portfolio not found")
    return _portfolio_view(db, row)


@router.post(
    "/portfolios/{portfolio_id}/start",
    response_model=PaperPortfolio,
    dependencies=[Depends(require_recent_owner_mutation)],
)
def start_paper_portfolio(
    portfolio_id: Annotated[str, Path(min_length=1, max_length=80)],
    http_request: Request,
    owner: Annotated[AuthSession, Depends(require_recent_owner_mutation)],
    db: Annotated[Session, Depends(get_db_session)],
) -> PaperPortfolio:
    settings: Settings = http_request.app.state.settings
    if settings.app_env != "test":
        _research_ready, paper_ready = simulation_worker_status(
            settings, http_request.app.state.database_engine
        )
        if not paper_ready:
            raise HTTPException(status_code=503, detail="Local paper worker is unavailable")
    try:
        row = start_portfolio(
            db,
            owner_key=owner.owner_key,
            portfolio_id=portfolio_id,
            request_id=getattr(http_request.state, "request_id", None),
        )
    except PaperConflict:
        raise HTTPException(status_code=409, detail="Paper portfolio cannot be restarted") from None
    if row is None:
        raise HTTPException(status_code=404, detail="Paper portfolio not found")
    return _portfolio_view(db, row)


@router.post(
    "/portfolios/{portfolio_id}/pause",
    response_model=PaperPortfolio,
    dependencies=[Depends(require_owner_mutation)],
)
def pause_paper_portfolio(
    portfolio_id: Annotated[str, Path(min_length=1, max_length=80)],
    http_request: Request,
    owner: Annotated[AuthSession, Depends(require_owner_mutation)],
    db: Annotated[Session, Depends(get_db_session)],
) -> PaperPortfolio:
    row = pause_portfolio(
        db,
        owner_key=owner.owner_key,
        portfolio_id=portfolio_id,
        request_id=getattr(http_request.state, "request_id", None),
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Paper portfolio not found")
    return _portfolio_view(db, row)


@router.get(
    "/portfolios/{portfolio_id}/events",
    response_model=PaperEventPage,
    dependencies=[Depends(require_owner)],
)
def get_paper_portfolio_events(
    portfolio_id: Annotated[str, Path(min_length=1, max_length=80)],
    owner: Annotated[AuthSession, Depends(require_owner)],
    db: Annotated[Session, Depends(get_db_session)],
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    before_sequence: Annotated[int | None, Query(alias="beforeSequence", ge=1)] = None,
) -> PaperEventPage:
    rows = paper_portfolio_events(
        db,
        owner_key=owner.owner_key,
        portfolio_id=portfolio_id,
        limit=limit + 1,
        before_sequence=before_sequence,
    )
    if rows is None:
        raise HTTPException(status_code=404, detail="Paper portfolio not found")
    page = rows[:limit]
    return PaperEventPage(
        mode="simulation",
        source="local_paper",
        portfolio_id=portfolio_id,
        items=[_paper_event_item(db, row) for row in page],
        next_before_sequence=page[-1].sequence if len(rows) > limit and page else None,
    )


def _paper_event_item(db: Session, row: object) -> PaperEventItem:
    event = cast(PaperLedgerEventRecord, row)
    decision = db.scalar(
        select(PaperRiskDecisionRecord).where(
            PaperRiskDecisionRecord.portfolio_id == event.portfolio_id,
            PaperRiskDecisionRecord.owner_key == event.owner_key,
            PaperRiskDecisionRecord.execution_mode == "simulation",
            PaperRiskDecisionRecord.event_seq == event.sequence,
        )
    )
    reason_codes: list[str] = []
    decision_name: Literal["approved", "rejected", "risk_reducing"] | None = None
    decision_id: str | None = None
    if decision is not None:
        try:
            decoded = json.loads(decision.reason_codes_json)
        except json.JSONDecodeError:
            raise HTTPException(
                status_code=503,
                detail="Paper risk record is unavailable",
            ) from None
        if not isinstance(decoded, list) or any(not isinstance(code, str) for code in decoded):
            raise HTTPException(status_code=503, detail="Paper risk record is unavailable")
        if decision.decision not in {"approved", "rejected", "risk_reducing"}:
            raise HTTPException(status_code=503, detail="Paper risk record is unavailable")
        reason_codes = decoded
        decision_name = cast(
            Literal["approved", "rejected", "risk_reducing"],
            decision.decision,
        )
        decision_id = decision.id
    if event.event_type not in {
        "intent",
        "fill",
        "fee",
        "financing",
        "external_flow",
        "mark",
        "risk_breach",
    }:
        raise HTTPException(status_code=503, detail="Paper ledger record is unavailable")
    return PaperEventItem(
        event_id=event.id,
        sequence=event.sequence,
        mode="simulation",
        source="backtest_report_replay",
        liquidity_observed=False,
        event_type=cast(
            Literal[
                "intent",
                "fill",
                "fee",
                "financing",
                "external_flow",
                "mark",
                "risk_breach",
            ],
            event.event_type,
        ),
        decision_id=decision_id,
        risk_decision=decision_name,
        risk_reason_codes=reason_codes,
        instrument=event.instrument,
        signed_units=None if event.signed_units is None else str(event.signed_units),
        price=None if event.price is None else str(event.price),
        fee=None if event.fee is None else str(event.fee),
        financing=None if event.financing is None else str(event.financing),
        currency=event.currency,
        observed_at=event.observed_at,
        payload_hash=event.payload_hash,
    )


@router.get(
    "/portfolios/{portfolio_id}/audit",
    response_model=PaperAuditPage,
    dependencies=[Depends(require_owner)],
)
def get_paper_portfolio_audit(
    portfolio_id: Annotated[str, Path(min_length=1, max_length=80)],
    owner: Annotated[AuthSession, Depends(require_owner)],
    settings: Annotated[Settings, Depends(get_settings)],
    db: Annotated[Session, Depends(get_db_session)],
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
) -> PaperAuditPage:
    filters: dict[str, object] = {}
    position = decode_page_cursor(
        cursor=cursor,
        settings=settings,
        scope=f"{owner.owner_key}:{portfolio_id}",
        resource="paper_audit",
        filters=filters,
    )
    portfolio = db.scalar(
        select(PaperPortfolioRecord).where(
            PaperPortfolioRecord.id == portfolio_id,
            PaperPortfolioRecord.owner_key == owner.owner_key,
            PaperPortfolioRecord.execution_mode == "simulation",
        )
    )
    if portfolio is None:
        raise HTTPException(status_code=404, detail="Paper portfolio not found")
    query = select(PaperAuditEventRecord).where(
        PaperAuditEventRecord.portfolio_id == portfolio_id,
        PaperAuditEventRecord.owner_key == owner.owner_key,
        PaperAuditEventRecord.execution_mode == "simulation",
    )
    if position is not None:
        query = query.where(
            or_(
                PaperAuditEventRecord.created_at < position.timestamp,
                and_(
                    PaperAuditEventRecord.created_at == position.timestamp,
                    PaperAuditEventRecord.id < position.item_id,
                ),
            )
        )
    rows = list(
        db.scalars(
            query.order_by(
                PaperAuditEventRecord.created_at.desc(),
                PaperAuditEventRecord.id.desc(),
            ).limit(limit + 1)
        ).all()
    )
    page = rows[:limit]
    for row in page:
        if row.event_type not in {
            "created",
            "started",
            "paused",
            "replay_completed",
            "replay_fault",
        }:
            raise HTTPException(status_code=503, detail="Paper audit record is unavailable")
    return PaperAuditPage(
        mode="simulation",
        source="local_paper",
        portfolio_id=portfolio_id,
        as_of=datetime.now(UTC),
        items=[
            PaperAuditItem(
                audit_id=row.id,
                source="local_paper",
                generation=row.generation,
                event_type=cast(
                    Literal["created", "started", "paused", "replay_completed", "replay_fault"],
                    row.event_type,
                ),
                request_id=row.request_id,
                created_at=row.created_at,
            )
            for row in page
        ],
        next_cursor=(
            encode_page_cursor(
                settings=settings,
                scope=f"{owner.owner_key}:{portfolio_id}",
                resource="paper_audit",
                filters=filters,
                timestamp=page[-1].created_at,
                item_id=page[-1].id,
            )
            if len(rows) > limit
            else None
        ),
    )
