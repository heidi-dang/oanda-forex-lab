"""Authenticated, CSRF-protected Practice lifecycle controls."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Annotated, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from backend.api.auth import authenticate_owner_request, get_settings
from backend.api.pagination import decode_page_cursor, encode_page_cursor
from backend.brokers.oanda_practice_orders import PracticeOrderError
from backend.brokers.oanda_read_only import PracticeAPIError
from backend.core.config import Settings
from backend.execution.practice import PracticeExecutionService
from backend.execution.reductions import (
    RiskReductionDisabled,
    RiskReductionPreview,
    RiskReductionRequest,
    RiskReductionService,
)
from backend.storage.database import get_db_session
from backend.storage.models import (
    AuditEvent,
    AuthSession,
    PracticeOrderIntent,
    RiskPolicyVersionRecord,
    StrategyVersionRecord,
)

router = APIRouter(prefix="/api/v1/engine", tags=["engine"])


def _camel_case(name: str) -> str:
    first, *rest = name.split("_")
    return first + "".join(piece.title() for piece in rest)


class ArmInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    confirmation: Literal["ARM PRACTICE"]


class ResetFaultInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    confirmation: Literal["RESET PRACTICE FAULT"]


class RiskReductionConfirmInput(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        alias_generator=_camel_case,
        populate_by_name=True,
    )

    preview_id: UUID
    confirmation: str = Field(
        pattern=r"^CONFIRM (CANCEL_ORDER|CLOSE_TRADE|FLATTEN) [a-f0-9]{10}$",
        min_length=26,
        max_length=64,
    )


class EngineStatus(BaseModel):
    model_config = ConfigDict(alias_generator=lambda n: _camel_case(n), populate_by_name=True)

    mode: Literal["simulation", "practice"]
    state: Literal["paused", "armed", "fault", "unavailable"]
    generation: int
    latch_reason: str | None
    reconciliation_healthy: bool
    last_reconciled_at: datetime | None
    order_submission_enabled: bool


class EngineActionResult(BaseModel):
    model_config = EngineStatus.model_config

    state: Literal["paused", "armed", "fault"]
    generation: int
    latch_reason: str | None


class ReconciliationResult(BaseModel):
    model_config = ConfigDict(alias_generator=lambda n: _camel_case(n), populate_by_name=True)

    status: Literal["clean", "drift", "failed"]
    reconciliation_id: str
    last_transaction_id: str
    discrepancies: list[str]
    created_at: datetime


class ActivityItem(BaseModel):
    model_config = ConfigDict(alias_generator=lambda n: _camel_case(n), populate_by_name=True)

    id: str
    source: Literal["practice"]
    instrument: str
    state: str
    created_at: datetime
    strategy_id: str


class ActivityPage(BaseModel):
    model_config = ConfigDict(alias_generator=lambda n: _camel_case(n), populate_by_name=True)

    mode: Literal["practice"]
    source: Literal["practice"]
    as_of: datetime
    items: list[ActivityItem]
    next_cursor: str | None


class AuditItem(BaseModel):
    model_config = ConfigDict(alias_generator=lambda n: _camel_case(n), populate_by_name=True)

    id: str
    source: Literal["practice"]
    actor: str
    event_type: str
    request_id: str
    created_at: datetime


class AuditPage(BaseModel):
    model_config = ConfigDict(alias_generator=lambda n: _camel_case(n), populate_by_name=True)

    mode: Literal["practice"]
    source: Literal["practice"]
    as_of: datetime
    items: list[AuditItem]
    next_cursor: str | None


class AccountSummary(BaseModel):
    model_config = ConfigDict(alias_generator=lambda n: _camel_case(n), populate_by_name=True)

    available: bool
    mode: Literal["simulation", "practice"]
    source: Literal["practice_read_only", "unavailable"]
    as_of: datetime | None
    currency: str | None
    balance: str | None
    nav: str | None
    margin_available: str | None


class StrategyOrderPreflightInput(BaseModel):
    model_config = ConfigDict(
        alias_generator=_camel_case,
        populate_by_name=True,
        extra="forbid",
        frozen=True,
    )

    strategy_version_id: str = Field(min_length=1, max_length=80)
    risk_policy_version_id: str = Field(min_length=1, max_length=80)
    instrument: str = Field(pattern=r"^[A-Z]{3}_[A-Z]{3}$")


class StrategyOrderPreflightResult(BaseModel):
    model_config = ConfigDict(alias_generator=_camel_case, populate_by_name=True)

    status: Literal["blocked"]
    intent_created: Literal[False] = False
    intent_id: None = None
    strategy_version_id: str
    risk_policy_version_id: str
    instrument: str
    blockers: list[str]
    order_submission_enabled: Literal[False] = False
    as_of: datetime


def _service(request: Request) -> PracticeExecutionService:
    return cast(PracticeExecutionService, request.app.state.practice_execution)


def _risk_reductions(request: Request) -> RiskReductionService:
    return cast(RiskReductionService, request.app.state.risk_reductions)


def require_owner(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    db: Annotated[Session, Depends(get_db_session)],
) -> AuthSession:
    return authenticate_owner_request(request, settings, db)


def require_owner_mutation(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    db: Annotated[Session, Depends(get_db_session)],
) -> AuthSession:
    return authenticate_owner_request(request, settings, db, require_csrf=True)


def require_recent_owner_mutation(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    db: Annotated[Session, Depends(get_db_session)],
) -> AuthSession:
    return authenticate_owner_request(
        request,
        settings,
        db,
        require_csrf=True,
        require_recent_auth=True,
    )


@router.get("/status", response_model=EngineStatus, dependencies=[Depends(require_owner)])
def engine_status(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    db: Annotated[Session, Depends(get_db_session)],
) -> EngineStatus:
    control = _service(request).read_control(db)
    return EngineStatus(
        mode=settings.execution_mode,
        state=control.state if control is not None else "unavailable",
        generation=control.generation if control is not None else 0,
        latch_reason=control.latch_reason if control is not None else None,
        reconciliation_healthy=control.reconciliation_healthy if control is not None else False,
        last_reconciled_at=control.last_reconciled_at if control is not None else None,
        order_submission_enabled=False,
    )


@router.post(
    "/strategy-orders/preflight",
    response_model=StrategyOrderPreflightResult,
    dependencies=[Depends(require_recent_owner_mutation)],
)
def strategy_order_preflight(
    payload: StrategyOrderPreflightInput,
    request: Request,
    owner: Annotated[AuthSession, Depends(require_recent_owner_mutation)],
    db: Annotated[Session, Depends(get_db_session)],
) -> StrategyOrderPreflightResult:
    """Validate registry ownership and report blockers without creating or dispatching an order."""
    strategy = db.scalar(
        select(StrategyVersionRecord).where(
            StrategyVersionRecord.id == payload.strategy_version_id,
            StrategyVersionRecord.owner_key == owner.owner_key,
            StrategyVersionRecord.approved.is_(True),
        )
    )
    risk_policy = db.scalar(
        select(RiskPolicyVersionRecord).where(
            RiskPolicyVersionRecord.id == payload.risk_policy_version_id,
            RiskPolicyVersionRecord.owner_key == owner.owner_key,
            RiskPolicyVersionRecord.approved.is_(True),
        )
    )
    if strategy is None or risk_policy is None:
        raise HTTPException(status_code=404, detail="Approved strategy or risk policy not found")

    settings: Settings = request.app.state.settings
    blockers = [
        "G1_NOT_ACCEPTED",
        "G2_NOT_ACCEPTED",
        "AUTHORITATIVE_RISK_SNAPSHOT_PROVIDER_UNAVAILABLE",
        "STRATEGY_SIGNAL_PROVIDER_UNAVAILABLE",
        "PRACTICE_DISPATCH_PATH_DISABLED",
    ]
    if settings.execution_mode != "practice":
        blockers.append("PRACTICE_MODE_REQUIRED")

    return StrategyOrderPreflightResult(
        status="blocked",
        strategy_version_id=strategy.id,
        risk_policy_version_id=risk_policy.id,
        instrument=payload.instrument,
        blockers=blockers,
        as_of=datetime.now(UTC),
    )


@router.post(
    "/reconcile",
    response_model=ReconciliationResult,
    dependencies=[Depends(require_owner_mutation)],
)
def reconcile_practice(
    request: Request,
    db: Annotated[Session, Depends(get_db_session)],
) -> ReconciliationResult:
    try:
        record = _service(request).reconcile(db)
    except Exception as exc:
        if isinstance(exc, HTTPException):
            raise
        raise HTTPException(
            status_code=503, detail="Practice reconciliation is unavailable"
        ) from None
    return ReconciliationResult(
        status=record.status,
        reconciliation_id=record.id,
        last_transaction_id=record.last_transaction_id,
        discrepancies=json.loads(record.discrepancy_codes_json),
        created_at=record.created_at,
    )


@router.post(
    "/arm",
    response_model=EngineActionResult,
    dependencies=[Depends(require_recent_owner_mutation)],
)
def arm_practice(
    payload: ArmInput,
    request: Request,
    db: Annotated[Session, Depends(get_db_session)],
) -> EngineActionResult:
    try:
        control = _service(request).arm(db, confirmation=payload.confirmation)
    except Exception:
        raise HTTPException(status_code=409, detail="Practice engine is not ready to arm") from None
    return EngineActionResult(
        state=control.state,
        generation=control.generation,
        latch_reason=control.latch_reason,
    )


@router.post(
    "/pause",
    response_model=EngineActionResult,
    dependencies=[Depends(require_owner_mutation)],
)
def pause_practice(
    request: Request,
    db: Annotated[Session, Depends(get_db_session)],
) -> EngineActionResult:
    control = _service(request).pause(db)
    return EngineActionResult(
        state=control.state,
        generation=control.generation,
        latch_reason=control.latch_reason,
    )


@router.post(
    "/emergency-stop",
    response_model=EngineActionResult,
    dependencies=[Depends(require_owner_mutation)],
)
def emergency_stop_practice(
    request: Request,
    db: Annotated[Session, Depends(get_db_session)],
) -> EngineActionResult:
    control = _service(request).emergency_stop(db)
    return EngineActionResult(
        state=control.state,
        generation=control.generation,
        latch_reason=control.latch_reason,
    )


@router.post(
    "/reset-fault",
    response_model=EngineActionResult,
    dependencies=[Depends(require_recent_owner_mutation)],
)
def reset_practice_fault(
    payload: ResetFaultInput,
    request: Request,
    db: Annotated[Session, Depends(get_db_session)],
) -> EngineActionResult:
    try:
        control = _service(request).reset_fault(db, confirmation=payload.confirmation)
    except Exception:
        raise HTTPException(status_code=409, detail="Practice fault reset is unavailable") from None
    return EngineActionResult(
        state=control.state,
        generation=control.generation,
        latch_reason=control.latch_reason,
    )


@router.post(
    "/risk-reductions/preview",
    response_model=RiskReductionPreview,
    dependencies=[Depends(require_owner_mutation)],
)
def preview_risk_reduction(
    payload: RiskReductionRequest,
    request: Request,
    db: Annotated[Session, Depends(get_db_session)],
) -> RiskReductionPreview:
    try:
        return _risk_reductions(request).preview(db, payload)
    except PracticeOrderError:
        raise HTTPException(
            status_code=409,
            detail="Risk-reduction preview is unavailable or no longer safe",
        ) from None


@router.post(
    "/risk-reductions/confirm",
    response_model=RiskReductionPreview,
    dependencies=[Depends(require_recent_owner_mutation)],
)
def confirm_risk_reduction(
    payload: RiskReductionConfirmInput,
    request: Request,
    db: Annotated[Session, Depends(get_db_session)],
) -> RiskReductionPreview:
    try:
        return _risk_reductions(request).confirm(
            db,
            preview_id=str(payload.preview_id),
            confirmation=payload.confirmation,
        )
    except RiskReductionDisabled:
        raise HTTPException(
            status_code=503,
            detail="Mock-only reduction transport is not configured",
        ) from None
    except PracticeOrderError:
        raise HTTPException(
            status_code=409,
            detail="Risk-reduction confirmation is unavailable",
        ) from None


@router.post(
    "/flatten/preview",
    response_model=RiskReductionPreview,
    dependencies=[Depends(require_owner_mutation)],
)
def preview_flatten(
    payload: RiskReductionRequest,
    request: Request,
    db: Annotated[Session, Depends(get_db_session)],
) -> RiskReductionPreview:
    if payload.action != "flatten":
        raise HTTPException(status_code=422, detail="Flatten preview requires the flatten action")
    return preview_risk_reduction(payload, request, db)


@router.post(
    "/flatten/confirm",
    response_model=RiskReductionPreview,
    dependencies=[Depends(require_recent_owner_mutation)],
)
def confirm_flatten(
    payload: RiskReductionConfirmInput,
    request: Request,
    db: Annotated[Session, Depends(get_db_session)],
) -> RiskReductionPreview:
    if not payload.confirmation.startswith("CONFIRM FLATTEN "):
        raise HTTPException(status_code=422, detail="Flatten confirmation phrase is invalid")
    return confirm_risk_reduction(payload, request, db)


@router.get("/activity", response_model=ActivityPage, dependencies=[Depends(require_owner)])
def engine_activity(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    db: Annotated[Session, Depends(get_db_session)],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
) -> ActivityPage:
    """Return bounded, sanitized persisted activity, never raw broker payloads."""
    try:
        account_hash = _service(request).account_scope_hash
    except PracticeOrderError:
        raise HTTPException(status_code=503, detail="Account activity is unavailable") from None
    position = decode_page_cursor(
        cursor,
        settings=settings,
        scope=account_hash,
        resource="practice-activity",
        filters={},
    )
    statement = select(PracticeOrderIntent).where(
        PracticeOrderIntent.execution_mode == "practice",
        PracticeOrderIntent.account_hash == account_hash,
    )
    if position:
        statement = statement.where(
            or_(
                PracticeOrderIntent.created_at < position.timestamp,
                and_(
                    PracticeOrderIntent.created_at == position.timestamp,
                    PracticeOrderIntent.id < position.item_id,
                ),
            )
        )
    rows = db.scalars(
        statement.order_by(
            PracticeOrderIntent.created_at.desc(),
            PracticeOrderIntent.id.desc(),
        ).limit(limit + 1)
    ).all()
    next_cursor = None
    if len(rows) > limit:
        row = rows[limit - 1]
        next_cursor = encode_page_cursor(
            settings=settings,
            scope=account_hash,
            resource="practice-activity",
            filters={},
            timestamp=row.created_at,
            item_id=row.id,
        )
    return ActivityPage(
        mode="practice",
        source="practice",
        as_of=datetime.now(UTC),
        items=[
            ActivityItem(
                id=row.id,
                source="practice",
                instrument=row.instrument,
                state=row.state,
                created_at=row.created_at,
                strategy_id=row.strategy_id,
            )
            for row in rows[:limit]
        ],
        next_cursor=next_cursor,
    )


@router.get("/audit", response_model=AuditPage, dependencies=[Depends(require_owner)])
def engine_audit(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    db: Annotated[Session, Depends(get_db_session)],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
) -> AuditPage:
    try:
        account_hash = _service(request).account_scope_hash
    except PracticeOrderError:
        raise HTTPException(status_code=503, detail="Account audit is unavailable") from None
    position = decode_page_cursor(
        cursor,
        settings=settings,
        scope=account_hash,
        resource="practice-audit",
        filters={},
    )
    statement = select(AuditEvent).where(AuditEvent.account_hash == account_hash)
    if position:
        statement = statement.where(
            or_(
                AuditEvent.created_at < position.timestamp,
                and_(
                    AuditEvent.created_at == position.timestamp,
                    AuditEvent.id < position.item_id,
                ),
            )
        )
    rows = db.scalars(
        statement.order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc()).limit(limit + 1)
    ).all()
    next_cursor = None
    if len(rows) > limit:
        row = rows[limit - 1]
        next_cursor = encode_page_cursor(
            settings=settings,
            scope=account_hash,
            resource="practice-audit",
            filters={},
            timestamp=row.created_at,
            item_id=row.id,
        )
    return AuditPage(
        mode="practice",
        source="practice",
        as_of=datetime.now(UTC),
        items=[
            AuditItem(
                id=row.id,
                source="practice",
                actor=row.actor,
                event_type=row.event_type,
                request_id=row.request_id,
                created_at=row.created_at,
            )
            for row in rows[:limit]
        ],
        next_cursor=next_cursor,
    )


@router.get(
    "/account-summary",
    response_model=AccountSummary,
    dependencies=[Depends(require_owner)],
)
def account_summary(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> AccountSummary:
    """Read-only account summary; no fabricated simulation balances."""
    client = _service(request).read_client
    if settings.execution_mode != "practice" or client is None:
        return AccountSummary(
            available=False,
            mode=settings.execution_mode,
            source="unavailable",
            as_of=None,
            currency=None,
            balance=None,
            nav=None,
            margin_available=None,
        )
    try:
        snapshot = client.get_account_snapshot()
    except PracticeAPIError:
        raise HTTPException(status_code=503, detail="Account summary unavailable") from None
    return AccountSummary(
        available=True,
        mode="practice",
        source="practice_read_only",
        as_of=datetime.now(UTC),
        currency=snapshot.currency,
        balance=str(snapshot.balance),
        nav=str(snapshot.nav),
        margin_available=str(snapshot.margin_available),
    )
