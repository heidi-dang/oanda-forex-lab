"""Resend transport and durable, idempotent alert outbox processing."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol
from uuid import uuid4

import httpx
from sqlalchemy import and_, or_, select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from backend.alerts.config import AlertMonitorConfiguration
from backend.storage.models import AlertEventRecord, AlertMonitorStateRecord

RESEND_EMAIL_URL = "https://api.resend.com/emails"
RESEND_USER_AGENT = "oanda-forex-lab-alerts/1.0"
MAX_DELIVERY_ATTEMPTS = 3
RETRY_DELAYS = (15, 60)
DELIVERY_LEASE = timedelta(seconds=30)
MONITOR_COMPONENT = "simulation_worker"
ALERT_MONITOR_LOCK_KEY = 918273647
SAFE_ERROR_CODES = frozenset(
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

AlertEventType = Literal["worker_unavailable", "worker_recovered", "delivery_test"]


@dataclass(frozen=True)
class AlertMessage:
    id: str
    idempotency_key: str
    event_type: AlertEventType
    component: str


@dataclass(frozen=True)
class DeliveryResult:
    delivered: bool
    retryable: bool
    error_code: str | None = None


@dataclass(frozen=True)
class DispatchResult:
    event_id: str | None
    delivery_state: str
    error_code: str | None = None


class AlertTransport(Protocol):
    def send(self, message: AlertMessage) -> DeliveryResult: ...


class ResendTransport:
    """Fixed-host Resend client. Provider errors never retain response bodies."""

    def __init__(
        self,
        configuration: AlertMonitorConfiguration,
        *,
        client: httpx.Client | None = None,
    ) -> None:
        self._configuration = configuration
        self._owns_client = client is None
        self._client = client or httpx.Client(
            timeout=httpx.Timeout(connect=2.0, read=5.0, write=5.0, pool=2.0),
            follow_redirects=False,
        )

    def send(self, message: AlertMessage) -> DeliveryResult:
        configuration = self._configuration
        if not configuration.alert_delivery_configured:
            return DeliveryResult(False, False, "delivery_internal_error")
        assert configuration.resend_api_key is not None
        subject, text_body = _message_content(message.event_type)
        try:
            response = self._client.post(
                RESEND_EMAIL_URL,
                headers={
                    "Authorization": (f"Bearer {configuration.resend_api_key.get_secret_value()}"),
                    "Content-Type": "application/json",
                    "Idempotency-Key": message.idempotency_key,
                    "User-Agent": RESEND_USER_AGENT,
                },
                json={
                    "from": configuration.alerts_from_email,
                    "to": [configuration.alerts_to_email],
                    "subject": subject,
                    "text": text_body,
                },
            )
        except httpx.TimeoutException:
            return DeliveryResult(False, True, "provider_timeout")
        except httpx.RequestError:
            return DeliveryResult(False, True, "network_error")
        if 200 <= response.status_code < 300:
            return DeliveryResult(True, False)
        if response.status_code == 429:
            return DeliveryResult(False, True, "rate_limited")
        if response.status_code in {408} or response.status_code >= 500:
            return DeliveryResult(False, True, "provider_unavailable")
        if response.status_code in {401, 403}:
            return DeliveryResult(False, False, "provider_auth_failed")
        return DeliveryResult(False, False, "provider_rejected")

    def close(self) -> None:
        if self._owns_client:
            self._client.close()


def _message_content(event_type: AlertEventType) -> tuple[str, str]:
    if event_type == "worker_unavailable":
        return (
            "OANDA Forex Lab: simulation worker unavailable",
            "Simulation worker readiness is unavailable. New research and paper jobs "
            "are blocked. Check the service status and operations runbook. Treat "
            "unknown state as unhealthy; this alert does not describe broker exposure.",
        )
    if event_type == "worker_recovered":
        return (
            "OANDA Forex Lab: simulation worker recovered",
            "The simulation worker is available again. Review the dashboard and "
            "confirm current job state before resuming work. No broker action was taken.",
        )
    return (
        "OANDA Forex Lab: alert delivery verification",
        "This is the owner-requested alert-channel verification message. No broker "
        "request or order was made.",
    )


def _insert_event(session: Session, values: dict[str, object]) -> None:
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        session.execute(
            postgres_insert(AlertEventRecord)
            .values(**values)
            .on_conflict_do_nothing(index_elements=[AlertEventRecord.idempotency_key])
        )
    elif dialect == "sqlite":
        session.execute(
            sqlite_insert(AlertEventRecord)
            .values(**values)
            .on_conflict_do_nothing(index_elements=[AlertEventRecord.idempotency_key])
        )
    else:
        session.add(AlertEventRecord(**values))


def observe_worker_state(
    engine: Engine,
    *,
    available: bool,
    now: datetime | None = None,
) -> None:
    """Persist the monitor heartbeat and enqueue only readiness transitions."""
    observed_at = now or datetime.now(UTC)
    observed_state = "available" if available else "unavailable"
    with Session(engine) as session, session.begin():
        state = session.scalar(
            select(AlertMonitorStateRecord)
            .where(AlertMonitorStateRecord.component == MONITOR_COMPONENT)
            .with_for_update()
        )
        event_type: AlertEventType | None = None
        if state is None:
            generation = 1
            state = AlertMonitorStateRecord(
                component=MONITOR_COMPONENT,
                observed_state=observed_state,
                generation=generation,
                last_observed_at=observed_at,
                updated_at=observed_at,
            )
            session.add(state)
            if not available:
                event_type = "worker_unavailable"
        else:
            generation = state.generation
            if state.observed_state != observed_state:
                generation += 1
                state.observed_state = observed_state
                state.generation = generation
                event_type = "worker_recovered" if available else "worker_unavailable"
            state.last_observed_at = observed_at
            state.updated_at = observed_at
        session.flush()
        if event_type is not None:
            _insert_event(
                session,
                {
                    "id": str(uuid4()),
                    "idempotency_key": f"{MONITOR_COMPONENT}:{generation}:{observed_state}",
                    "component": MONITOR_COMPONENT,
                    "event_type": event_type,
                    "delivery_state": "pending",
                    "attempt_count": 0,
                    "next_attempt_at": observed_at,
                    "lease_until": None,
                    "last_attempt_at": None,
                    "last_error_code": None,
                    "delivered_at": None,
                    "created_at": observed_at,
                    "updated_at": observed_at,
                },
            )


def enqueue_delivery_test(engine: Engine, *, now: datetime | None = None) -> str:
    """Queue an explicit verification message with an independently unique key."""
    created_at = now or datetime.now(UTC)
    event_id = str(uuid4())
    with Session(engine) as session, session.begin():
        _insert_event(
            session,
            {
                "id": event_id,
                "idempotency_key": f"delivery-test:{event_id}",
                "component": "alert_delivery",
                "event_type": "delivery_test",
                "delivery_state": "pending",
                "attempt_count": 0,
                "next_attempt_at": created_at,
                "lease_until": None,
                "last_attempt_at": None,
                "last_error_code": None,
                "delivered_at": None,
                "created_at": created_at,
                "updated_at": created_at,
            },
        )
    return event_id


def dispatch_one(
    engine: Engine,
    configuration: AlertMonitorConfiguration,
    *,
    transport: AlertTransport | None = None,
    now: datetime | None = None,
) -> DispatchResult:
    """Claim and send at most one due event, outside the database transaction."""
    if not configuration.alert_delivery_configured:
        return DispatchResult(None, "not_configured")
    attempt_at = now or datetime.now(UTC)
    with Session(engine) as session, session.begin():
        expired_final_attempts = session.scalars(
            select(AlertEventRecord)
            .where(
                AlertEventRecord.delivery_state == "sending",
                AlertEventRecord.lease_until <= attempt_at,
                AlertEventRecord.attempt_count >= MAX_DELIVERY_ATTEMPTS,
            )
            .with_for_update(skip_locked=True)
        ).all()
        for expired_event in expired_final_attempts:
            expired_event.delivery_state = "failed"
            expired_event.lease_until = None
            expired_event.last_error_code = (
                expired_event.last_error_code or "delivery_internal_error"
            )
            expired_event.updated_at = attempt_at
        event = session.scalar(
            select(AlertEventRecord)
            .where(
                or_(
                    and_(
                        AlertEventRecord.delivery_state == "pending",
                        AlertEventRecord.next_attempt_at <= attempt_at,
                    ),
                    and_(
                        AlertEventRecord.delivery_state == "sending",
                        AlertEventRecord.lease_until <= attempt_at,
                        AlertEventRecord.attempt_count < MAX_DELIVERY_ATTEMPTS,
                    ),
                )
            )
            .order_by(AlertEventRecord.created_at, AlertEventRecord.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if event is None:
            return DispatchResult(None, "idle")
        event.delivery_state = "sending"
        event.attempt_count += 1
        event.last_attempt_at = attempt_at
        event.lease_until = attempt_at + DELIVERY_LEASE
        event.updated_at = attempt_at
        message = AlertMessage(
            id=event.id,
            idempotency_key=event.idempotency_key,
            event_type=event.event_type,  # type: ignore[arg-type]
            component=event.component,
        )
        attempt_count = event.attempt_count

    sender = transport or ResendTransport(configuration)
    owns_sender = transport is None
    try:
        try:
            result = sender.send(message)
        except Exception:
            result = DeliveryResult(False, False, "delivery_internal_error")
    finally:
        if owns_sender and isinstance(sender, ResendTransport):
            sender.close()

    with Session(engine) as session, session.begin():
        event = session.get(AlertEventRecord, message.id)
        if event is None:
            return DispatchResult(message.id, "unavailable", "delivery_internal_error")
        event.lease_until = None
        event.updated_at = attempt_at
        if result.delivered:
            event.delivery_state = "delivered"
            event.delivered_at = attempt_at
            event.last_error_code = None
        else:
            error_code = (
                result.error_code
                if result.error_code in SAFE_ERROR_CODES
                else "delivery_internal_error"
            )
            event.last_error_code = error_code
            if result.retryable and attempt_count < MAX_DELIVERY_ATTEMPTS:
                event.delivery_state = "pending"
                retry_delay = RETRY_DELAYS[attempt_count - 1]
                event.next_attempt_at = attempt_at + timedelta(seconds=retry_delay)
            else:
                event.delivery_state = "failed"
        return DispatchResult(
            message.id,
            event.delivery_state,
            event.last_error_code,
        )
