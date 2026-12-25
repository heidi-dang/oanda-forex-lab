"""Scoped, expiring risk-reduction previews with an injected test-only transport."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.brokers.oanda_practice_orders import PracticeOrderError
from backend.core.config import Settings
from backend.execution.practice import (
    RECONCILIATION_MAX_AGE,
    PracticeExecutionService,
    _as_utc,
)
from backend.storage.models import (
    AuditEvent,
    PracticeOrderIntent,
    PracticeRiskReductionIntent,
    PracticeRuntimeControl,
    PracticeTradeProjection,
)

PREVIEW_LIFETIME = timedelta(seconds=90)


def _camel_case(name: str) -> str:
    first, *rest = name.split("_")
    return first + "".join(part.title() for part in rest)


class RiskReductionRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        alias_generator=_camel_case,
        populate_by_name=True,
    )

    action: Literal["cancel_order", "close_trade", "flatten"]
    idempotency_key: str = Field(min_length=16, max_length=128)
    target_id: str | None = Field(default=None, min_length=1, max_length=64)
    requested_units: str | None = Field(
        default=None,
        max_length=38,
        pattern=r"^(?:0|[1-9][0-9]*)(?:\.[0-9]+)?$",
    )

    @model_validator(mode="after")
    def validate_action_fields(self) -> RiskReductionRequest:
        if self.action == "cancel_order" and (
            self.target_id is None or self.requested_units is not None
        ):
            raise ValueError("Cancel requires an order intent and no unit amount")
        if self.action == "close_trade" and (
            self.target_id is None or self.requested_units is None
        ):
            raise ValueError("Close requires a trade and an exact positive unit amount")
        if self.requested_units is not None:
            amount = Decimal(self.requested_units)
            if not amount.is_finite() or amount <= 0:
                raise ValueError("Requested reduction units must be a positive finite decimal")
        if self.action == "flatten" and (
            self.target_id is not None or self.requested_units is not None
        ):
            raise ValueError("Flatten does not accept caller-selected targets or units")
        return self


class ReductionTarget(BaseModel):
    model_config = RiskReductionRequest.model_config

    kind: Literal["cancel_order", "close_trade"]
    target_id: str
    signed_units: Decimal | None = None


class RiskReductionPreview(BaseModel):
    model_config = RiskReductionRequest.model_config

    id: str
    action: Literal["cancel_order", "close_trade", "flatten"]
    state: Literal["previewed", "submitting", "completed", "partial", "unknown", "expired"]
    targets: tuple[ReductionTarget, ...]
    confirmation: str
    expires_at: datetime
    mock_only: Literal[True] = True


class ReductionTransportResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["completed", "partial", "unknown"]
    result_code: str = Field(min_length=1, max_length=64)


class RiskReductionTransport(Protocol):
    test_only_transport: bool

    def execute(self, *, plan: dict[str, object]) -> ReductionTransportResult: ...


class RiskReductionDisabled(PracticeOrderError):
    """Raised when the test-only reduction transport is not explicitly injected."""


class RiskReductionService:
    """Only an injected test transport can perform the mock effect."""

    def __init__(
        self,
        settings: Settings,
        execution_service: PracticeExecutionService,
        *,
        transport: RiskReductionTransport | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.settings = settings
        self.execution_service = execution_service
        self.transport = transport
        self.clock = clock

    def preview(
        self,
        session: Session,
        request: RiskReductionRequest,
    ) -> RiskReductionPreview:
        key_hash = hashlib.sha256(request.idempotency_key.encode()).hexdigest()
        with self.execution_service._executor_lock(session, blocking=True) as lock:
            lock.assert_held()
            account_hash = self.execution_service.account_scope_hash
            existing = session.scalar(
                select(PracticeRiskReductionIntent).where(
                    PracticeRiskReductionIntent.execution_mode == "practice",
                    PracticeRiskReductionIntent.account_hash == account_hash,
                    PracticeRiskReductionIntent.idempotency_key_hash == key_hash,
                )
            )
            now = self._now()
            if existing is not None:
                stored_request = json.loads(existing.plan_json)["request"]
                requested_semantics = {
                    "action": request.action,
                    "target_id": request.target_id,
                    "requested_units": request.requested_units,
                }
                if stored_request != requested_semantics:
                    raise PracticeOrderError(
                        "Risk-reduction idempotency key conflicts with its plan"
                    )
                if existing.state == "previewed" and _as_utc(existing.expires_at) <= now:
                    existing.state = "expired"
                    existing.updated_at = now
                    session.commit()
                return self._response(existing)

            control = self.execution_service._lock_control(session)
            self._require_fresh_control(control, account_hash)
            plan = self._build_plan(session, account_hash, request)
            plan_json = _canonical_json(plan)
            plan_hash = hashlib.sha256(plan_json.encode("utf-8")).hexdigest()
            intent = PracticeRiskReductionIntent(
                id=str(uuid.uuid4()),
                execution_mode="practice",
                account_hash=account_hash,
                action=request.action,
                idempotency_key_hash=key_hash,
                plan_hash=plan_hash,
                plan_json=plan_json,
                state="previewed",
                expires_at=now + PREVIEW_LIFETIME,
                created_at=now,
                updated_at=now,
            )
            session.add(intent)
            self._audit(
                session,
                "practice.risk_reduction_previewed",
                {"intent_id": intent.id, "action": intent.action, "plan_hash": plan_hash},
            )
            session.commit()
            return self._response(intent)

    def confirm(
        self,
        session: Session,
        *,
        preview_id: str,
        confirmation: str,
    ) -> RiskReductionPreview:
        with self.execution_service._executor_lock(session, blocking=True) as lock:
            lock.assert_held()
            account_hash = self.execution_service.account_scope_hash
            intent = session.scalar(
                select(PracticeRiskReductionIntent)
                .where(
                    PracticeRiskReductionIntent.id == preview_id,
                    PracticeRiskReductionIntent.execution_mode == "practice",
                    PracticeRiskReductionIntent.account_hash == account_hash,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if intent is None:
                raise PracticeOrderError("Risk-reduction preview is unavailable")
            if intent.state in {"completed", "partial", "unknown", "submitting", "expired"}:
                return self._response(intent)

            now = self._now()
            if intent.state != "previewed" or _as_utc(intent.expires_at) <= now:
                intent.state = "expired"
                intent.updated_at = now
                session.commit()
                return self._response(intent)
            if confirmation != _confirmation(intent.action, intent.plan_hash):
                raise PracticeOrderError("Risk-reduction confirmation does not match this preview")
            if (
                self.settings.app_env != "test"
                or self.transport is None
                or not self.transport.test_only_transport
            ):
                raise RiskReductionDisabled("Mock-only risk-reduction transport is unavailable")

            control = self.execution_service._lock_control(session)
            self._require_fresh_control(control, account_hash)
            current_plan = self._build_plan(
                session,
                account_hash,
                RiskReductionRequest.model_validate(
                    {
                        **json.loads(intent.plan_json)["request"],
                        "idempotency_key": intent.idempotency_key_hash,
                    }
                ),
            )
            current_hash = hashlib.sha256(_canonical_json(current_plan).encode()).hexdigest()
            if current_hash != intent.plan_hash:
                intent.state = "expired"
                intent.result_code = "TARGETS_CHANGED"
                intent.updated_at = now
                session.commit()
                return self._response(intent)

            intent.state = "submitting"
            intent.dispatch_cutoff_at = now
            intent.updated_at = now
            control.reconciliation_healthy = False
            control.generation += 1
            if control.state != "fault":
                control.state = "paused"
                control.latch_reason = "risk_reduction_in_flight"
            control.updated_at = now
            self._audit(
                session,
                "practice.risk_reduction_admitted",
                {
                    "intent_id": intent.id,
                    "action": intent.action,
                    "plan_hash": intent.plan_hash,
                    "generation": control.generation,
                },
            )
            session.commit()

            try:
                result = self.transport.execute(plan=current_plan)
            except Exception:
                result = ReductionTransportResult(
                    status="unknown",
                    result_code="MOCK_OUTCOME_UNKNOWN",
                )
            intent = session.scalar(
                select(PracticeRiskReductionIntent)
                .where(
                    PracticeRiskReductionIntent.id == preview_id,
                    PracticeRiskReductionIntent.account_hash == account_hash,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            control = self.execution_service._lock_control(session)
            if intent is None:
                raise PracticeOrderError("Risk-reduction result could not be persisted")
            intent.state = result.status
            intent.result_code = result.result_code
            intent.updated_at = self._now()
            control.reconciliation_healthy = False
            control.generation += 1
            if result.status in {"partial", "unknown"}:
                control.state = "fault"
                control.latch_reason = "risk_reduction_uncertain"
            elif control.state != "fault":
                control.state = "paused"
                control.latch_reason = "risk_reduction_reconcile_required"
            self._audit(
                session,
                f"practice.risk_reduction_{result.status}",
                {
                    "intent_id": intent.id,
                    "action": intent.action,
                    "result_code": result.result_code,
                    "generation": control.generation,
                },
            )
            session.commit()
            return self._response(intent)

    def _build_plan(
        self,
        session: Session,
        account_hash: str,
        request: RiskReductionRequest,
    ) -> dict[str, object]:
        unresolved = session.scalar(
            select(PracticeOrderIntent.id)
            .where(
                PracticeOrderIntent.execution_mode == "practice",
                PracticeOrderIntent.account_hash == account_hash,
                PracticeOrderIntent.state.in_(("submitting", "unknown", "part_filled")),
            )
            .limit(1)
        )
        if unresolved is not None:
            raise PracticeOrderError("Unresolved entries prevent a safe reduction preview")
        unresolved_reduction = session.scalar(
            select(PracticeRiskReductionIntent.id)
            .where(
                PracticeRiskReductionIntent.execution_mode == "practice",
                PracticeRiskReductionIntent.account_hash == account_hash,
                PracticeRiskReductionIntent.state.in_(("submitting", "unknown", "partial")),
            )
            .limit(1)
        )
        if unresolved_reduction is not None:
            raise PracticeOrderError("Unresolved reductions prevent a new reduction preview")

        targets: list[dict[str, object]] = []
        if request.action == "cancel_order":
            intent = session.scalar(
                select(PracticeOrderIntent).where(
                    PracticeOrderIntent.execution_mode == "practice",
                    PracticeOrderIntent.account_hash == account_hash,
                    PracticeOrderIntent.id == request.target_id,
                    PracticeOrderIntent.state == "working",
                    PracticeOrderIntent.broker_order_id.is_not(None),
                )
            )
            if intent is None or intent.broker_order_id is None:
                raise PracticeOrderError("Only a reconciled working order can be cancelled")
            targets.append(
                {
                    "kind": "cancel_order",
                    "target_id": intent.id,
                    "broker_order_id": intent.broker_order_id,
                }
            )
        elif request.action == "close_trade":
            trade = session.scalar(
                select(PracticeTradeProjection).where(
                    PracticeTradeProjection.execution_mode == "practice",
                    PracticeTradeProjection.account_hash == account_hash,
                    PracticeTradeProjection.broker_trade_id == request.target_id,
                    PracticeTradeProjection.state == "open",
                )
            )
            if (
                trade is None
                or request.requested_units is None
                or Decimal(request.requested_units) > abs(trade.signed_units)
            ):
                raise PracticeOrderError("Requested close exceeds the reconciled trade exposure")
            requested_units = Decimal(request.requested_units)
            signed_units = -requested_units.copy_sign(trade.signed_units)
            targets.append(
                {
                    "kind": "close_trade",
                    "target_id": trade.broker_trade_id,
                    "signed_units": str(signed_units),
                }
            )
        else:
            trades = list(
                session.scalars(
                    select(PracticeTradeProjection).where(
                        PracticeTradeProjection.execution_mode == "practice",
                        PracticeTradeProjection.account_hash == account_hash,
                        PracticeTradeProjection.state == "open",
                        PracticeTradeProjection.signed_units != 0,
                    )
                )
            )
            orders = list(
                session.scalars(
                    select(PracticeOrderIntent).where(
                        PracticeOrderIntent.execution_mode == "practice",
                        PracticeOrderIntent.account_hash == account_hash,
                        PracticeOrderIntent.state == "working",
                        PracticeOrderIntent.broker_order_id.is_not(None),
                    )
                )
            )
            targets.extend(
                {
                    "kind": "close_trade",
                    "target_id": trade.broker_trade_id,
                    "signed_units": str(-trade.signed_units),
                }
                for trade in sorted(trades, key=lambda item: item.broker_trade_id)
            )
            targets.extend(
                {
                    "kind": "cancel_order",
                    "target_id": order.id,
                    "broker_order_id": order.broker_order_id,
                }
                for order in sorted(orders, key=lambda item: item.id)
                if order.broker_order_id is not None
            )
        if not targets:
            raise PracticeOrderError("There is no reconciled exposure to reduce")
        if len(targets) > 100:
            raise PracticeOrderError("Risk-reduction target limit exceeded")
        return {
            "execution_mode": "practice",
            "account_hash": account_hash,
            "action": request.action,
            "request": {
                "action": request.action,
                "target_id": request.target_id,
                "requested_units": request.requested_units,
            },
            "targets": targets,
            "increases_exposure": False,
        }

    def _require_fresh_control(
        self,
        control: PracticeRuntimeControl,
        account_hash: str,
    ) -> None:
        now = self._now()
        if (
            control.execution_mode != "practice"
            or control.account_hash != account_hash
            or control.state == "armed"
            or not control.reconciliation_healthy
            or control.last_reconciled_at is None
            or _as_utc(control.last_reconciled_at) > now
            or now - _as_utc(control.last_reconciled_at) > RECONCILIATION_MAX_AGE
        ):
            raise PracticeOrderError("A paused, fresh account reconciliation is required")

    def _response(self, intent: PracticeRiskReductionIntent) -> RiskReductionPreview:
        plan = json.loads(intent.plan_json)
        return RiskReductionPreview(
            id=intent.id,
            action=intent.action,
            state=intent.state,
            targets=tuple(
                ReductionTarget(
                    kind=target["kind"],
                    target_id=target["target_id"],
                    signed_units=target.get("signed_units"),
                )
                for target in plan["targets"]
            ),
            confirmation=_confirmation(intent.action, intent.plan_hash),
            expires_at=_as_utc(intent.expires_at),
        )

    def _audit(self, session: Session, event_type: str, context: dict[str, object]) -> None:
        session.add(
            AuditEvent(
                id=str(uuid.uuid4()),
                actor="owner",
                event_type=event_type,
                request_id=str(uuid.uuid4()),
                context_json=_canonical_json(context),
                account_hash=self.execution_service.account_scope_hash,
                created_at=self._now(),
            )
        )

    def _now(self) -> datetime:
        value = self.clock()
        if value.tzinfo is None:
            raise PracticeOrderError("Risk-reduction clock must be timezone-aware")
        return value.astimezone(UTC)


def _confirmation(action: str, plan_hash: str) -> str:
    return f"CONFIRM {action.upper()} {plan_hash[:10]}"


def _canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
