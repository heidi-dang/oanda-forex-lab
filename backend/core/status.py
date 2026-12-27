"""Safe status projections; never serialize broker secrets or account IDs."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict
from sqlalchemy import Engine, inspect, select, text
from sqlalchemy.exc import SQLAlchemyError

from backend.alerts.status import get_alert_health
from backend.core.config import Settings
from backend.core.identity import practice_account_hash
from backend.storage.models import PracticeRuntimeControl
from backend.workers.health import research_queue_health, simulation_worker_status

RuntimeState = Literal["paused", "armed", "fault", "unavailable"]
RECONCILIATION_MAX_AGE = timedelta(seconds=15)
REQUIRED_TABLES = {
    "alembic_version",
    "auth_sessions",
    "login_attempts",
    "owner_credentials",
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
    "practice_risk_reduction_intents",
    "audit_events",
    "alert_monitor_state",
    "alert_events",
}
REQUIRED_COLUMNS = {
    "practice_runtime_control": {
        "account_hash",
        "last_account_balance",
        "last_account_realized_pl",
        "last_account_financing",
        "last_account_commission",
        "last_account_guaranteed_fees",
    },
    "practice_order_intents": {"dispatch_cutoff_at"},
    "audit_events": {"account_hash"},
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
    research_worker_ready: bool
    paper_worker_ready: bool
    research_queue_state: Literal["unknown", "idle", "queued", "progressing", "stale"]
    research_queue_queued_count: int
    research_queue_running_count: int
    research_queue_stale_count: int
    research_queue_last_progress_at: datetime | None
    alerts_configured: bool
    alert_monitor_state: Literal["running", "unavailable"]
    alert_delivery_state: Literal[
        "disabled", "not_configured", "idle", "pending", "healthy", "degraded", "unavailable"
    ]
    alert_pending_count: int
    alert_failed_count: int
    alert_last_error_code: str | None
    alert_last_attempt_at: datetime | None
    alert_last_success_at: datetime | None
    updated_at: datetime


class ReadinessStatus(BaseModel):
    model_config = SystemStatus.model_config

    ready: bool
    state: RuntimeState
    reasons: list[str]
    broker_order_submission_enabled: bool
    research_worker_ready: bool
    paper_worker_ready: bool


def _control_state(
    settings: Settings,
    engine: Engine | None,
) -> tuple[RuntimeState, bool, datetime | None]:
    account_hash = practice_account_hash(settings)
    if engine is None or account_hash is None:
        return "unavailable", False, None
    try:
        with engine.connect() as connection:
            row = connection.execute(
                select(
                    PracticeRuntimeControl.state,
                    PracticeRuntimeControl.reconciliation_healthy,
                    PracticeRuntimeControl.last_reconciled_at,
                ).where(
                    PracticeRuntimeControl.execution_mode == "practice",
                    PracticeRuntimeControl.account_hash == account_hash,
                )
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
    control = _control_state(settings, engine)
    research_ready, paper_ready = simulation_worker_status(settings, engine)
    research_queue = research_queue_health(engine)
    alert_health = get_alert_health(settings, engine)
    return SystemStatus(
        mode=settings.execution_mode,
        state=_runtime_state(settings, control),
        practice_credentials_configured=settings.practice_credentials_configured,
        broker_order_submission_enabled=settings.broker_order_submission_enabled,
        broker_adapter_implemented=True,
        research_worker_ready=research_ready,
        paper_worker_ready=paper_ready,
        research_queue_state=research_queue.state,
        research_queue_queued_count=research_queue.queued_count,
        research_queue_running_count=research_queue.running_count,
        research_queue_stale_count=research_queue.stale_count,
        research_queue_last_progress_at=research_queue.last_progress_at,
        alerts_configured=alert_health.alerts_configured,
        alert_monitor_state=alert_health.alert_monitor_state,
        alert_delivery_state=alert_health.alert_delivery_state,
        alert_pending_count=alert_health.alert_pending_count,
        alert_failed_count=alert_health.alert_failed_count,
        alert_last_error_code=alert_health.alert_last_error_code,
        alert_last_attempt_at=alert_health.alert_last_attempt_at,
        alert_last_success_at=alert_health.alert_last_success_at,
        updated_at=datetime.now(UTC),
    )


def get_readiness_status(settings: Settings, engine: Engine | None = None) -> ReadinessStatus:
    reasons: list[str] = []
    research_ready, paper_ready = simulation_worker_status(settings, engine)
    control: tuple[RuntimeState, bool, datetime | None] = ("unavailable", False, None)
    if not settings.owner_auth_configured:
        reasons.append("owner_auth_not_configured")
    if engine is None:
        reasons.append("database_not_configured")
    else:
        try:
            with engine.connect() as connection:
                connection.execute(text("SELECT 1"))
                schema_inspector = inspect(connection)
                tables = set(schema_inspector.get_table_names())
                missing_columns = any(
                    not columns
                    <= {column["name"] for column in schema_inspector.get_columns(table)}
                    for table, columns in REQUIRED_COLUMNS.items()
                    if table in tables
                )
            if not REQUIRED_TABLES.issubset(tables) or missing_columns:
                reasons.append("database_migrations_pending")
            control = _control_state(settings, engine)
        except SQLAlchemyError:
            reasons.append("database_unavailable")
    state = _runtime_state(settings, control)
    if settings.execution_mode == "simulation" and settings.app_env != "test":
        if not research_ready:
            reasons.append("research_worker_unavailable")
        if not paper_ready:
            reasons.append("paper_worker_unavailable")
    if settings.execution_mode == "practice":
        if not settings.practice_credentials_configured:
            reasons.append("practice_credentials_unavailable")
        if not settings.practice_identity_configured:
            reasons.append("practice_account_identity_unavailable")
        if state == "unavailable":
            reasons.append("practice_runtime_state_unavailable")
        elif state == "fault":
            reasons.append("practice_engine_fault")
    return ReadinessStatus(
        ready=not reasons,
        state=state,
        reasons=reasons,
        broker_order_submission_enabled=settings.broker_order_submission_enabled,
        research_worker_ready=research_ready,
        paper_worker_ready=paper_ready,
    )
