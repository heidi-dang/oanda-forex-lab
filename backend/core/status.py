"""Safe status projections; never serialize broker secrets or account IDs."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import SQLAlchemyError

from backend.core.config import Settings


class SystemStatus(BaseModel):
    model_config = ConfigDict(
        alias_generator=lambda name: (
            name.split("_")[0] + "".join(part.title() for part in name.split("_")[1:])
        ),
        populate_by_name=True,
    )

    mode: Literal["simulation", "practice"]
    state: Literal["paused", "fault"]
    practice_credentials_configured: bool
    broker_order_submission_enabled: bool
    broker_adapter_implemented: bool
    updated_at: datetime


class ReadinessStatus(BaseModel):
    model_config = SystemStatus.model_config

    ready: bool
    state: Literal["paused", "fault"]
    reasons: list[str]
    broker_order_submission_enabled: bool


def get_system_status(settings: Settings) -> SystemStatus:
    return SystemStatus(
        mode=settings.execution_mode,
        state="paused",
        practice_credentials_configured=settings.practice_credentials_configured,
        broker_order_submission_enabled=settings.broker_order_submission_enabled,
        broker_adapter_implemented=True,
        updated_at=datetime.now(UTC),
    )


def get_readiness_status(settings: Settings, engine: Engine | None = None) -> ReadinessStatus:
    reasons: list[str] = []
    if not settings.owner_auth_configured:
        reasons.append("owner_auth_not_configured")
    if engine is None:
        reasons.append("database_not_configured")
    else:
        try:
            with engine.connect() as connection:
                connection.execute(text("SELECT 1"))
                tables = set(inspect(connection).get_table_names())
            required_tables = {
                "auth_sessions",
                "login_attempts",
                "market_candles",
                "dataset_manifests",
                "practice_runtime_control",
                "practice_order_intents",
                "practice_broker_transactions",
                "practice_trade_projections",
                "practice_reconciliation_records",
                "audit_events",
            }
            if not required_tables.issubset(tables):
                reasons.append("database_migrations_pending")
        except SQLAlchemyError:
            reasons.append("database_unavailable")
    return ReadinessStatus(
        ready=not reasons,
        state="paused",
        reasons=reasons,
        broker_order_submission_enabled=settings.broker_order_submission_enabled,
    )
