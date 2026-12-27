from __future__ import annotations

import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from threading import Event
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

import backend.alerts.main as alert_main
import backend.alerts.monitor as alert_monitor
from backend.alerts.config import AlertMonitorConfiguration, load_alert_monitor_configuration
from backend.alerts.delivery import (
    MAX_DELIVERY_ATTEMPTS,
    RESEND_EMAIL_URL,
    RESEND_USER_AGENT,
    AlertMessage,
    DeliveryResult,
    DispatchResult,
    ResendTransport,
    dispatch_one,
    enqueue_delivery_test,
    observe_worker_state,
)
from backend.alerts.monitor import monitor_once
from backend.alerts.status import get_alert_health
from backend.core.config import Settings
from backend.core.status import get_readiness_status, get_system_status
from backend.storage.models import AlertEventRecord, AlertMonitorStateRecord, Base


@pytest.fixture()
def alert_engine() -> Iterator[Engine]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    try:
        yield engine
    finally:
        engine.dispose()


def _configuration(**overrides: object) -> AlertMonitorConfiguration:
    values: dict[str, object] = {
        "database_url": "postgresql://synthetic:synthetic@localhost/alerts",
        "app_env": "test",
        "alerts_enabled": True,
        "resend_api_key": "synthetic-resend-key",
        "alerts_from_email": "alerts@example.test",
        "alerts_to_email": "owner@example.test",
    }
    values.update(overrides)
    return AlertMonitorConfiguration(**values)


class _SequenceTransport:
    def __init__(self, *results: DeliveryResult) -> None:
        self.results = list(results)
        self.messages: list[AlertMessage] = []

    def send(self, message: AlertMessage) -> DeliveryResult:
        self.messages.append(message)
        return self.results.pop(0)


def test_resend_success_uses_fixed_host_and_idempotency_header() -> None:
    captured: dict[str, object] = {}

    def respond(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["authorization"] = request.headers["authorization"]
        captured["idempotency"] = request.headers["idempotency-key"]
        captured["user_agent"] = request.headers["user-agent"]
        captured["body"] = request.read().decode()
        return httpx.Response(200, json={"id": "provider-message-id"})

    config = _configuration()
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        result = ResendTransport(config, client=client).send(
            AlertMessage(
                id="event-id",
                idempotency_key="simulation_worker:2:unavailable",
                event_type="worker_unavailable",
                component="simulation_worker",
            )
        )

    assert result == DeliveryResult(True, False)
    assert captured["url"] == RESEND_EMAIL_URL
    assert captured["authorization"] == "Bearer synthetic-resend-key"
    assert captured["idempotency"] == "simulation_worker:2:unavailable"
    assert captured["user_agent"] == RESEND_USER_AGENT
    assert "worker readiness is unavailable" in str(captured["body"])


def test_resend_timeout_and_rejection_return_sanitized_codes() -> None:
    def timeout(_request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("synthetic-resend-key owner@example.test")

    timeout_client = httpx.Client(transport=httpx.MockTransport(timeout))
    timeout_result = ResendTransport(_configuration(), client=timeout_client).send(
        AlertMessage("event-id", "key-timeout", "worker_unavailable", "simulation_worker")
    )
    timeout_client.close()

    reject_client = httpx.Client(
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                401,
                json={"message": "synthetic-resend-key owner@example.test"},
            )
        )
    )
    rejected = ResendTransport(_configuration(), client=reject_client).send(
        AlertMessage("event-id-2", "key-rejected", "worker_unavailable", "simulation_worker")
    )
    reject_client.close()

    assert timeout_result == DeliveryResult(False, True, "provider_timeout")
    assert rejected == DeliveryResult(False, False, "provider_auth_failed")
    assert "synthetic-resend-key" not in repr(timeout_result)
    assert "owner@example.test" not in repr(rejected)


def test_resend_redirect_is_not_followed() -> None:
    requested_urls: list[str] = []

    def redirect(request: httpx.Request) -> httpx.Response:
        requested_urls.append(str(request.url))
        return httpx.Response(307, headers={"Location": "https://attacker.example/collect"})

    client = httpx.Client(transport=httpx.MockTransport(redirect))
    result = ResendTransport(_configuration(), client=client).send(
        AlertMessage("event-id", "key-redirect", "worker_unavailable", "simulation_worker")
    )
    client.close()

    assert result == DeliveryResult(False, False, "provider_rejected")
    assert requested_urls == [RESEND_EMAIL_URL]


def test_delivery_is_disabled_without_complete_owner_configuration(
    alert_engine: Engine,
) -> None:
    event_id = enqueue_delivery_test(alert_engine)
    transport = _SequenceTransport(DeliveryResult(True, False))
    config = _configuration(alerts_enabled=False)

    result = dispatch_one(alert_engine, config, transport=transport)

    assert result.delivery_state == "not_configured"
    assert transport.messages == []
    with Session(alert_engine) as session:
        event = session.get(AlertEventRecord, event_id)
        assert event is not None
        assert event.delivery_state == "pending"
        assert event.attempt_count == 0


def test_practice_mode_or_order_submission_cannot_enable_alert_delivery(
    alert_engine: Engine,
) -> None:
    event_id = enqueue_delivery_test(alert_engine)
    transport = _SequenceTransport(DeliveryResult(True, False))
    config = _configuration(
        execution_mode="practice",
        broker_order_submission_enabled=True,
    )

    result = dispatch_one(alert_engine, config, transport=transport)

    assert result.delivery_state == "not_configured"
    assert transport.messages == []
    with Session(alert_engine) as session:
        event = session.get(AlertEventRecord, event_id)
        assert event is not None
        assert event.attempt_count == 0


def test_empty_provider_key_is_not_a_configured_delivery_channel() -> None:
    settings = Settings(
        _env_file=None,
        alerts_enabled=True,
        resend_api_key="",
        alerts_from_email="alerts@example.test",
        alerts_to_email="owner@example.test",
    )

    assert settings.alert_delivery_configured is False
    assert _configuration(resend_api_key="").alert_delivery_configured is False


def test_bounded_retry_exhaustion_and_idempotency(alert_engine: Engine) -> None:
    now = datetime.now(UTC)
    event_id = enqueue_delivery_test(alert_engine, now=now)
    transport = _SequenceTransport(
        DeliveryResult(False, True, "provider_timeout"),
        DeliveryResult(False, True, "rate_limited"),
        DeliveryResult(False, True, "provider_unavailable"),
    )
    config = _configuration()

    first = dispatch_one(alert_engine, config, transport=transport, now=now)
    early = dispatch_one(
        alert_engine,
        config,
        transport=transport,
        now=now + timedelta(seconds=14),
    )
    second = dispatch_one(
        alert_engine,
        config,
        transport=transport,
        now=now + timedelta(seconds=15),
    )
    third = dispatch_one(
        alert_engine,
        config,
        transport=transport,
        now=now + timedelta(seconds=75),
    )

    assert first.delivery_state == "pending"
    assert early.delivery_state == "idle"
    assert second.delivery_state == "pending"
    assert third.delivery_state == "failed"
    assert len(transport.messages) == MAX_DELIVERY_ATTEMPTS
    assert len({message.idempotency_key for message in transport.messages}) == 1
    with Session(alert_engine) as session:
        event = session.get(AlertEventRecord, event_id)
        assert event is not None
        assert event.attempt_count == MAX_DELIVERY_ATTEMPTS
        assert event.last_error_code == "provider_unavailable"


def test_delivery_recovers_after_a_retry(alert_engine: Engine) -> None:
    now = datetime.now(UTC)
    event_id = enqueue_delivery_test(alert_engine, now=now)
    transport = _SequenceTransport(
        DeliveryResult(False, True, "provider_timeout"),
        DeliveryResult(True, False),
    )
    config = _configuration()

    first = dispatch_one(alert_engine, config, transport=transport, now=now)
    recovered = dispatch_one(
        alert_engine,
        config,
        transport=transport,
        now=now + timedelta(seconds=15),
    )

    assert first.delivery_state == "pending"
    assert recovered.delivery_state == "delivered"
    with Session(alert_engine) as session:
        event = session.get(AlertEventRecord, event_id)
        assert event is not None
        assert event.attempt_count == 2
        assert event.last_error_code is None
        assert event.delivered_at is not None


def test_crashed_final_attempt_cannot_exceed_retry_limit(alert_engine: Engine) -> None:
    now = datetime.now(UTC)
    event_id = enqueue_delivery_test(alert_engine, now=now - timedelta(minutes=1))
    with Session(alert_engine) as session:
        event = session.get(AlertEventRecord, event_id)
        assert event is not None
        event.delivery_state = "sending"
        event.attempt_count = MAX_DELIVERY_ATTEMPTS
        event.lease_until = now - timedelta(seconds=1)
        event.last_error_code = "provider_timeout"
        session.commit()
    transport = _SequenceTransport()

    result = dispatch_one(alert_engine, _configuration(), transport=transport, now=now)

    assert result.delivery_state == "idle"
    assert transport.messages == []
    with Session(alert_engine) as session:
        event = session.get(AlertEventRecord, event_id)
        assert event is not None
        assert event.delivery_state == "failed"
        assert event.attempt_count == MAX_DELIVERY_ATTEMPTS
        assert event.last_error_code == "provider_timeout"


def test_success_and_duplicate_readiness_observations(alert_engine: Engine) -> None:
    now = datetime.now(UTC)
    observe_worker_state(alert_engine, available=False, now=now)
    observe_worker_state(alert_engine, available=False, now=now + timedelta(seconds=1))
    observe_worker_state(alert_engine, available=True, now=now + timedelta(seconds=2))
    transport = _SequenceTransport(
        DeliveryResult(True, False),
        DeliveryResult(True, False),
    )
    config = _configuration()

    first = dispatch_one(
        alert_engine,
        config,
        transport=transport,
        now=now + timedelta(seconds=2),
    )
    second = dispatch_one(
        alert_engine,
        config,
        transport=transport,
        now=now + timedelta(seconds=2),
    )
    third = dispatch_one(
        alert_engine,
        config,
        transport=transport,
        now=now + timedelta(seconds=2),
    )

    assert first.delivery_state == "delivered"
    assert second.delivery_state == "delivered"
    assert third.delivery_state == "idle"
    assert [message.event_type for message in transport.messages] == [
        "worker_unavailable",
        "worker_recovered",
    ]
    with Session(alert_engine) as session:
        assert session.scalar(select(func.count()).select_from(AlertEventRecord)) == 2
        assert (
            session.scalar(
                select(func.count())
                .select_from(AlertEventRecord)
                .where(AlertEventRecord.delivery_state == "delivered")
            )
            == 2
        )


def test_monitor_records_unavailable_and_recovery_without_provider(
    alert_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import backend.alerts.monitor as monitor

    now = datetime.now(UTC)
    config = _configuration(alerts_enabled=False)
    readiness = (False, False)
    monkeypatch.setattr(
        monitor,
        "simulation_worker_status",
        lambda _configuration, _engine: readiness,
    )

    unavailable = monitor_once(config, alert_engine, now=now)
    assert unavailable.delivery_state == "not_configured"
    with Session(alert_engine) as session:
        assert session.scalar(select(AlertMonitorStateRecord.observed_state)) == "unavailable"
        event = session.scalar(select(AlertEventRecord))
        assert event is not None
        assert event.event_type == "worker_unavailable"
        assert event.delivery_state == "pending"

    readiness = (True, True)
    recovered = monitor_once(config, alert_engine, now=now + timedelta(seconds=1))
    assert recovered.delivery_state == "not_configured"
    with Session(alert_engine) as session:
        assert session.scalar(select(AlertMonitorStateRecord.observed_state)) == "available"
        event_types = list(
            session.scalars(
                select(AlertEventRecord.event_type).order_by(AlertEventRecord.created_at)
            )
        )
    assert event_types == ["worker_unavailable", "worker_recovered"]


def test_monitor_loop_releases_lease_after_shutdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shutdown = Event()
    engine = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    class _Lease:
        released = False

        def is_healthy(self) -> bool:
            return True

        def release(self) -> bool:
            self.released = True
            return True

    lease = _Lease()
    monkeypatch.setattr(
        alert_monitor.WorkerLease,
        "try_acquire",
        classmethod(lambda _cls, _engine, *, lock_key: lease),
    )
    monkeypatch.setattr(
        alert_monitor,
        "monitor_once",
        lambda *_args: (shutdown.set(), DispatchResult(None, "idle"))[1],
    )

    alert_monitor.run_alert_monitor(
        _configuration(),
        engine,  # type: ignore[arg-type]
        shutdown,
        poll_interval=0.01,
    )

    assert lease.released is True


def test_monitor_loop_rejects_duplicate_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
    monkeypatch.setattr(
        alert_monitor.WorkerLease,
        "try_acquire",
        classmethod(lambda _cls, _engine, *, lock_key: None),
    )

    with pytest.raises(alert_monitor.WorkerAlreadyRunning):
        alert_monitor.run_alert_monitor(
            _configuration(),
            engine,  # type: ignore[arg-type]
            Event(),
        )


def test_send_test_cli_fails_closed_before_opening_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "argv", ["alert-monitor", "--send-test"])
    monkeypatch.setattr(
        alert_main,
        "load_alert_monitor_configuration",
        lambda: _configuration(alerts_enabled=False),
    )
    monkeypatch.setattr(
        alert_main,
        "create_database_engine_from_url",
        lambda *_args: pytest.fail("disabled alert config must not connect to a database"),
    )

    assert alert_main.main() == 2


def test_send_test_cli_uses_only_stubbed_delivery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = create_engine("sqlite://")
    monkeypatch.setattr(sys, "argv", ["alert-monitor", "--send-test"])
    monkeypatch.setattr(
        alert_main,
        "load_alert_monitor_configuration",
        _configuration,
    )
    monkeypatch.setattr(
        alert_main,
        "create_database_engine_from_url",
        lambda _database_url: engine,
    )
    monkeypatch.setattr(
        alert_main,
        "enqueue_delivery_test",
        lambda _engine: "synthetic-test-event",
    )
    monkeypatch.setattr(
        alert_main,
        "dispatch_one",
        lambda *_args, **_kwargs: DispatchResult(
            "synthetic-test-event",
            "delivered",
        ),
    )

    try:
        assert alert_main.main() == 0
    finally:
        engine.dispose()


def test_unexpected_transport_error_is_redacted(alert_engine: Engine) -> None:
    event_id = enqueue_delivery_test(alert_engine)

    class LeakyFailure:
        def send(self, _message: AlertMessage) -> DeliveryResult:
            raise RuntimeError("synthetic-resend-key owner@example.test")

    result = dispatch_one(alert_engine, _configuration(), transport=LeakyFailure())
    with Session(alert_engine) as session:
        event = session.get(AlertEventRecord, event_id)
        assert event is not None
        assert event.delivery_state == "failed"
        assert event.last_error_code == "delivery_internal_error"
        assert "synthetic-resend-key" not in str(event.last_error_code)
        assert "owner@example.test" not in str(event.last_error_code)

    assert result.error_code == "delivery_internal_error"


def test_delivery_failure_is_visible_without_masking_worker_state(
    alert_engine: Engine,
) -> None:
    now = datetime.now(UTC)
    observe_worker_state(alert_engine, available=False, now=now)
    with Session(alert_engine) as session:
        event = session.scalar(select(AlertEventRecord))
        assert event is not None
        event.delivery_state = "failed"
        event.attempt_count = 3
        event.last_attempt_at = now
        event.last_error_code = "provider_auth_failed"
        session.commit()
    settings = Settings(
        _env_file=None,
        alerts_enabled=True,
        resend_api_key="synthetic-resend-key",
        alerts_from_email="alerts@example.test",
        alerts_to_email="owner@example.test",
    )

    system = get_system_status(settings, alert_engine)
    readiness = get_readiness_status(settings, alert_engine)
    health = get_alert_health(settings, alert_engine, now=now)

    assert system.research_worker_ready is False
    assert system.paper_worker_ready is False
    assert system.alert_delivery_state == "degraded"
    assert system.alert_failed_count == 1
    assert system.alert_last_error_code == "provider_auth_failed"
    assert readiness.research_worker_ready is False
    assert readiness.paper_worker_ready is False
    assert health.alert_monitor_state == "running"
    assert "synthetic-resend-key" not in system.model_dump_json()
    assert "owner@example.test" not in system.model_dump_json()


def test_stale_monitor_heartbeat_is_reported_unavailable(alert_engine: Engine) -> None:
    now = datetime.now(UTC)
    observe_worker_state(alert_engine, available=True, now=now)
    settings = Settings(_env_file=None)

    health = get_alert_health(
        settings,
        alert_engine,
        now=now + timedelta(seconds=31),
    )

    assert health.alert_monitor_state == "unavailable"
    assert health.alert_delivery_state == "disabled"


def test_alert_monitor_loads_only_alert_and_database_settings() -> None:
    configuration = load_alert_monitor_configuration(
        {
            "DATABASE_URL": "postgresql://synthetic:synthetic@localhost/alerts",
            "APP_ENV": "production",
            "ALERTS_ENABLED": "true",
            "RESEND_API_KEY": "synthetic-resend-key",
            "ALERTS_FROM_EMAIL": "alerts@example.test",
            "ALERTS_TO_EMAIL": "owner@example.test",
            "OANDA_PRACTICE_TOKEN": "must-not-be-read",
            "SESSION_SECRET": "must-not-be-read",
        }
    )

    assert configuration.alert_delivery_configured is True
    assert not hasattr(configuration, "oanda_practice_token")
    assert not hasattr(configuration, "session_secret")
    assert "synthetic-resend-key" not in repr(configuration)
