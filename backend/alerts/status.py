"""Sanitized alert monitor and delivery status for the system-status API."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.core.config import Settings
from backend.storage.models import AlertEventRecord, AlertMonitorStateRecord

MONITOR_STALE_AFTER = timedelta(seconds=30)
DeliveryState = Literal[
    "disabled",
    "not_configured",
    "idle",
    "pending",
    "healthy",
    "degraded",
    "unavailable",
]
MonitorState = Literal["running", "unavailable"]
_SAFE_ERROR_CODES = frozenset(
    {
        "provider_timeout",
        "network_error",
        "rate_limited",
        "provider_unavailable",
        "provider_auth_failed",
        "provider_rejected",
        "invalid_provider_response",
        "delivery_internal_error",
    }
)


@dataclass(frozen=True)
class AlertHealth:
    alerts_configured: bool
    alert_monitor_state: MonitorState
    alert_delivery_state: DeliveryState
    alert_pending_count: int
    alert_failed_count: int
    alert_last_error_code: str | None
    alert_last_attempt_at: datetime | None
    alert_last_success_at: datetime | None


def get_alert_health(
    settings: Settings,
    engine: Engine | None,
    *,
    now: datetime | None = None,
) -> AlertHealth:
    """Return independent, sanitized monitor and provider delivery signals."""
    current_time = now or datetime.now(UTC)
    configured = settings.alert_delivery_configured
    fallback_delivery: DeliveryState = (
        "disabled" if not settings.alerts_enabled else "not_configured"
    )
    if engine is None:
        return AlertHealth(
            configured,
            "unavailable",
            "unavailable" if configured else fallback_delivery,
            0,
            0,
            None,
            None,
            None,
        )

    try:
        with Session(engine) as session:
            monitor = session.get(AlertMonitorStateRecord, "simulation_worker")
            pending_count = int(
                session.scalar(
                    select(func.count())
                    .select_from(AlertEventRecord)
                    .where(AlertEventRecord.delivery_state.in_(("pending", "sending")))
                )
                or 0
            )
            failed_count = int(
                session.scalar(
                    select(func.count())
                    .select_from(AlertEventRecord)
                    .where(AlertEventRecord.delivery_state == "failed")
                )
                or 0
            )
            last_attempt_at = session.scalar(select(func.max(AlertEventRecord.last_attempt_at)))
            last_success_at = session.scalar(select(func.max(AlertEventRecord.delivered_at)))
            last_error_code = session.scalar(
                select(AlertEventRecord.last_error_code)
                .where(AlertEventRecord.last_error_code.is_not(None))
                .order_by(AlertEventRecord.last_attempt_at.desc())
                .limit(1)
            )
    except SQLAlchemyError:
        return AlertHealth(
            configured,
            "unavailable",
            "unavailable" if configured else fallback_delivery,
            0,
            0,
            None,
            None,
            None,
        )

    observed_at = monitor.last_observed_at if monitor is not None else None
    if observed_at is not None and observed_at.tzinfo is None:
        observed_at = observed_at.replace(tzinfo=UTC)
    monitor_state: MonitorState = (
        "running"
        if observed_at is not None and current_time - observed_at <= MONITOR_STALE_AFTER
        else "unavailable"
    )
    safe_error_code = last_error_code if last_error_code in _SAFE_ERROR_CODES else None
    if failed_count:
        delivery_state: DeliveryState = "degraded"
    elif not settings.alerts_enabled:
        delivery_state = "disabled"
    elif not configured:
        delivery_state = "not_configured"
    elif monitor_state == "unavailable":
        delivery_state = "unavailable"
    elif pending_count:
        delivery_state = "pending"
    elif last_success_at is not None:
        delivery_state = "healthy"
    else:
        delivery_state = "idle"

    return AlertHealth(
        configured,
        monitor_state,
        delivery_state,
        pending_count,
        failed_count,
        safe_error_code,
        last_attempt_at,
        last_success_at,
    )
