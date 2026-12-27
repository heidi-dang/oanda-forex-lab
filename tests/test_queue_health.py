from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.core.config import Settings
from backend.core.status import get_system_status
from backend.storage.models import Base, ResearchJobRecord
from backend.workers.health import research_queue_health


@pytest.fixture()
def queue_engine() -> Iterator[Engine]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    try:
        yield engine
    finally:
        engine.dispose()


def _insert_job(
    engine: Engine,
    *,
    state: str,
    created_at: datetime,
    heartbeat_at: datetime | None,
    lease_expires_at: datetime | None,
    updated_at: datetime | None = None,
) -> None:
    with Session(engine) as session:
        session.add(
            ResearchJobRecord(
                id=f"job-{state}-{created_at.timestamp()}",
                owner_key="owner-synthetic",
                execution_mode="simulation",
                experiment_id="experiment-synthetic",
                idempotency_key_hash=f"{state:0<64}"[:64],
                request_hash="a" * 64,
                state=state,
                progress=25 if state == "running" else 0,
                stage="backtesting" if state == "running" else "queued",
                lease_owner="worker-synthetic" if state == "running" else None,
                lease_expires_at=lease_expires_at,
                heartbeat_at=heartbeat_at,
                created_at=created_at,
                updated_at=updated_at or created_at,
            )
        )
        session.commit()


def test_fresh_running_heartbeat_reports_progressing(queue_engine: Engine) -> None:
    now = datetime(2026, 12, 27, 1, 0, tzinfo=UTC)
    _insert_job(
        queue_engine,
        state="running",
        created_at=now - timedelta(minutes=4),
        heartbeat_at=now - timedelta(seconds=10),
        lease_expires_at=now + timedelta(seconds=50),
    )

    health = research_queue_health(queue_engine, now=now)

    assert health.state == "progressing"
    assert health.queued_count == 0
    assert health.running_count == 1
    assert health.stale_count == 0
    assert health.last_progress_at == now - timedelta(seconds=10)


def test_stale_heartbeat_reports_stale_with_a_live_lease(queue_engine: Engine) -> None:
    now = datetime(2026, 12, 27, 1, 0, tzinfo=UTC)
    _insert_job(
        queue_engine,
        state="running",
        created_at=now - timedelta(minutes=3),
        heartbeat_at=now - timedelta(seconds=90),
        lease_expires_at=now + timedelta(seconds=30),
    )

    health = research_queue_health(queue_engine, now=now)

    assert health.state == "stale"
    assert health.running_count == 1
    assert health.stale_count == 1


def test_expired_running_lease_reports_stale_with_a_fresh_heartbeat(
    queue_engine: Engine,
) -> None:
    now = datetime(2026, 12, 27, 1, 0, tzinfo=UTC)
    _insert_job(
        queue_engine,
        state="running",
        created_at=now - timedelta(minutes=3),
        heartbeat_at=now - timedelta(seconds=10),
        lease_expires_at=now - timedelta(seconds=30),
    )

    health = research_queue_health(queue_engine, now=now)

    assert health.state == "stale"
    assert health.running_count == 1
    assert health.stale_count == 1


def test_empty_queue_reports_idle(queue_engine: Engine) -> None:
    health = research_queue_health(
        queue_engine,
        now=datetime(2026, 12, 27, 1, 0, tzinfo=UTC),
    )

    assert health.state == "idle"
    assert health.queued_count == 0
    assert health.running_count == 0
    assert health.stale_count == 0
    assert health.last_progress_at is None


def test_recently_queued_job_is_not_marked_stale(queue_engine: Engine) -> None:
    now = datetime(2026, 12, 27, 1, 0, tzinfo=UTC)
    _insert_job(
        queue_engine,
        state="queued",
        created_at=now - timedelta(seconds=10),
        heartbeat_at=None,
        lease_expires_at=None,
    )

    health = research_queue_health(queue_engine, now=now)

    assert health.state == "queued"
    assert health.queued_count == 1
    assert health.stale_count == 0


def test_requeued_job_uses_its_latest_state_change(queue_engine: Engine) -> None:
    now = datetime(2026, 12, 27, 1, 0, tzinfo=UTC)
    _insert_job(
        queue_engine,
        state="queued",
        created_at=now - timedelta(minutes=5),
        heartbeat_at=now - timedelta(seconds=5),
        lease_expires_at=None,
        updated_at=now - timedelta(seconds=5),
    )

    health = research_queue_health(queue_engine, now=now)

    assert health.state == "queued"
    assert health.queued_count == 1
    assert health.stale_count == 0


def test_old_unclaimed_job_reports_stale(queue_engine: Engine) -> None:
    now = datetime(2026, 12, 27, 1, 0, tzinfo=UTC)
    _insert_job(
        queue_engine,
        state="queued",
        created_at=now - timedelta(minutes=3),
        heartbeat_at=None,
        lease_expires_at=None,
        updated_at=now - timedelta(seconds=90),
    )

    health = research_queue_health(queue_engine, now=now)

    assert health.state == "stale"
    assert health.queued_count == 1
    assert health.running_count == 0
    assert health.stale_count == 1


def test_missing_or_unavailable_database_reports_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert research_queue_health(None).state == "unknown"

    engine = create_engine("sqlite://")

    def unavailable() -> None:
        raise SQLAlchemyError("synthetic database outage")

    monkeypatch.setattr(engine, "connect", unavailable)
    health = research_queue_health(engine)
    engine.dispose()

    assert health.state == "unknown"
    assert health.queued_count == 0
    assert health.running_count == 0
    assert health.last_progress_at is None


def test_system_status_contract_keeps_process_and_queue_signals_separate(
    queue_engine: Engine,
) -> None:
    settings = Settings(_env_file=None, app_env="test", execution_mode="simulation")

    status = get_system_status(settings, queue_engine)
    payload = status.model_dump(mode="json", by_alias=True)

    assert status.research_worker_ready is False
    assert status.research_queue_state == "idle"
    assert payload["researchWorkerReady"] is False
    assert payload["researchQueueState"] == "idle"
    assert payload["researchQueueQueuedCount"] == 0
    assert payload["researchQueueRunningCount"] == 0
