"""Authenticated, CSRF-protected Practice lifecycle controls."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Annotated, Literal, cast

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.api.auth import authenticate_owner_request, get_settings
from backend.brokers.oanda_read_only import PracticeAPIError
from backend.core.config import Settings
from backend.execution.practice import PracticeExecutionService
from backend.storage.database import get_db_session
from backend.storage.models import AuditEvent, PracticeOrderIntent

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


class EngineStatus(BaseModel):
    model_config = ConfigDict(alias_generator=lambda n: _camel_case(n), populate_by_name=True)

    mode: Literal["simulation", "practice"]
    state: Literal["paused", "armed", "fault"]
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


def _service(request: Request) -> PracticeExecutionService:
    return cast(PracticeExecutionService, request.app.state.practice_execution)


def require_owner(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    db: Annotated[Session, Depends(get_db_session)],
) -> None:
    authenticate_owner_request(request, settings, db)


def require_owner_mutation(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    db: Annotated[Session, Depends(get_db_session)],
) -> None:
    authenticate_owner_request(request, settings, db, require_csrf=True)


def require_recent_owner_mutation(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    db: Annotated[Session, Depends(get_db_session)],
) -> None:
    authenticate_owner_request(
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
        state=control.state if control is not None else "paused",
        generation=control.generation if control is not None else 0,
        latch_reason=control.latch_reason if control is not None else None,
        reconciliation_healthy=control.reconciliation_healthy if control is not None else False,
        last_reconciled_at=control.last_reconciled_at if control is not None else None,
        order_submission_enabled=False,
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


@router.get("/activity", dependencies=[Depends(require_owner)])
def engine_activity(
    db: Annotated[Session, Depends(get_db_session)],
    limit: int = 50,
    offset: int = 0,
) -> dict[str, object]:
    """Return bounded, sanitized persisted activity, never raw broker payloads."""
    if not 1 <= limit <= 100 or not 0 <= offset <= 10000:
        raise HTTPException(status_code=422, detail="Invalid pagination")
    rows = db.scalars(
        select(PracticeOrderIntent)
        .order_by(PracticeOrderIntent.created_at.desc(), PracticeOrderIntent.id.desc())
        .offset(offset)
        .limit(limit + 1)
    ).all()
    return {
        "items": [
            {
                "id": row.id,
                "instrument": row.instrument,
                "state": row.state,
                "createdAt": row.created_at.isoformat(),
                "strategyId": row.strategy_id,
            }
            for row in rows[:limit]
        ],
        "nextOffset": offset + limit if len(rows) > limit else None,
    }


@router.get("/audit", dependencies=[Depends(require_owner)])
def engine_audit(
    db: Annotated[Session, Depends(get_db_session)],
    limit: int = 50,
    offset: int = 0,
) -> dict[str, object]:
    if not 1 <= limit <= 100 or not 0 <= offset <= 10000:
        raise HTTPException(status_code=422, detail="Invalid pagination")
    rows = db.scalars(
        select(AuditEvent)
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .offset(offset)
        .limit(limit + 1)
    ).all()
    return {
        "items": [
            {
                "id": row.id,
                "actor": row.actor,
                "eventType": row.event_type,
                "createdAt": row.created_at.isoformat(),
            }
            for row in rows[:limit]
        ],
        "nextOffset": offset + limit if len(rows) > limit else None,
    }


@router.get("/account-summary", dependencies=[Depends(require_owner)])
def account_summary(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, object]:
    """Read-only account summary; no fabricated simulation balances."""
    client = _service(request).read_client
    if settings.execution_mode != "practice" or client is None:
        return {"available": False, "mode": settings.execution_mode}
    try:
        snapshot = client.get_account_snapshot()
    except PracticeAPIError:
        raise HTTPException(status_code=503, detail="Account summary unavailable") from None
    return {
        "available": True,
        "mode": "practice",
        "currency": snapshot.currency,
        "balance": str(snapshot.balance),
        "nav": str(snapshot.nav),
        "marginAvailable": str(snapshot.margin_available),
        "observedAt": datetime.now(UTC).isoformat(),
    }
