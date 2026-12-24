"""Safe status projections; never serialize broker secrets or account IDs."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict
from sqlalchemy import Engine, inspect, select, text
from sqlalchemy.exc import SQLAlchemyError

from backend.core.config import Settings
from backend.storage.models import PracticeRuntimeControl

RuntimeState = Literal["paused", "armed", "fault", "unavailable"]
RECONCILIATION_MAX_AGE = timedelta(seconds=15)
REQUIRED_TABLES = {
    "alembic_version",
    "auth_sessions",
    "login_attempts",
    "market_candles",
    "dataset_manifests",
    "dataset_candles",
    "research_experiments",
    "research_trials",
    "holdout_releases",
    "research_experiment_events",
    "practice_runtime_control",
    "practice_order_intents",
    "practice_risk_snapshots",
    "practice_broker_transactions",
    "practice_trade_projections",
    "practice_reconciliation_records",
    "audit_events",
}


class SystemStatus(BaseModel):
    model_config = ConfigDict(
        alias_generator=lambda name: (
            name.split("_")[0] + "".join(part.title() for part in name.split("_")[1:])
        ),
        populate_by_name=True,
    )

    mode: Literal["simulation", "practice"]
    state: RuntimeState
    practice_credentials_configured: bool
    broker_order_submission_enabled: bool
    broker_adapter_implemented: bool
    updated_at: datetime


class ReadinessStatus(BaseModel):
    model_config = SystemStatus.model_config

    ready: bool
    state: RuntimeState
    reasons: list[str]
    broker_order_submission_enabled: bool


def _control_state(engine: Engine | None) -> tuple[RuntimeState, bool, datetime | None]:
    if engine is None:
        return "unavailable", False, None
    try:
        with engine.connect() as connection:
            row = connection.execute(
                select(
                    PracticeRuntimeControl.state,
                    PracticeRuntimeControl.reconciliation_healthy,
                    PracticeRuntimeControl.last_reconciled_at,
                ).where(PracticeRuntimeControl.id == "practice")
            ).one_or_none()
    except SQLAlchemyError:
        return "unavailable", False, None
    if row is None or row.state not in {"paused", "armed", "fault"}:
        return "unavailable", False, None
    return row.state, bool(row.reconciliation_healthy), row.last_reconciled_at


def _runtime_state(
    settings: Settings,
    control: tuple[RuntimeState, bool, datetime | None],
) -> RuntimeState:
    state, reconciliation_healthy, last_reconciled_at = control
    if settings.execution_mode == "simulation":
        return "paused"
    if state == "armed":
        now = datetime.now(UTC)
        reconciled_at = last_reconciled_at
        if reconciled_at is not None and reconciled_at.tzinfo is None:
            reconciled_at = reconciled_at.replace(tzinfo=UTC)
        if (
            not settings.practice_credentials_configured
            or not settings.broker_order_submission_enabled
            or not reconciliation_healthy
            or reconciled_at is None
            or reconciled_at > now
            or now - reconciled_at > RECONCILIATION_MAX_AGE
        ):
            return "fault"
    return state


def get_system_status(settings: Settings, engine: Engine | None = None) -> SystemStatus:
    control = _control_state(engine)
    return SystemStatus(
        mode=settings.execution_mode,
        state=_runtime_state(settings, control),
        practice_credentials_configured=settings.practice_credentials_configured,
        broker_order_submission_enabled=settings.broker_order_submission_enabled,
        broker_adapter_implemented=True,
        updated_at=datetime.now(UTC),
    )


def get_readiness_status(settings: Settings, engine: Engine | None = None) -> ReadinessStatus:
    reasons: list[str] = []
    control: tuple[RuntimeState, bool, datetime | None] = ("unavailable", False, None)
    if not settings.owner_auth_configured:
        reasons.append("owner_auth_not_configured")
    if engine is None:
        reasons.append("database_not_configured")
    else:
        try:
            with engine.connect() as connection:
                connection.execute(text("SELECT 1"))
                tables = set(inspect(connection).get_table_names())
            if not REQUIRED_TABLES.issubset(tables):
                reasons.append("database_migrations_pending")
            control = _control_state(engine)
        except SQLAlchemyError:
            reasons.append("database_unavailable")
    state = _runtime_state(settings, control)
    if settings.execution_mode == "practice":
        if not settings.practice_credentials_configured:
            reasons.append("practice_credentials_unavailable")
        if state == "unavailable":
            reasons.append("practice_runtime_state_unavailable")
        elif state == "fault":
            reasons.append("practice_engine_fault")
    return ReadinessStatus(
        ready=not reasons,
        state=state,
        reasons=reasons,
        broker_order_submission_enabled=settings.broker_order_submission_enabled,
    )
