"""Worker availability checks shared by API status and job admission."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol

from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.storage.models import ResearchJobRecord
from backend.workers.lock import simulation_worker_is_active

ResearchQueueState = Literal["unknown", "idle", "queued", "progressing", "stale"]
RESEARCH_QUEUE_STALE_AFTER = timedelta(seconds=60)


@dataclass(frozen=True)
class ResearchQueueHealth:
    state: ResearchQueueState
    queued_count: int
    running_count: int
    stale_count: int
    last_progress_at: datetime | None


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def research_queue_health(
    engine: Engine | None, *, now: datetime | None = None
) -> ResearchQueueHealth:
    """Report persisted queue activity separately from worker process health."""
    unavailable = ResearchQueueHealth("unknown", 0, 0, 0, None)
    if engine is None:
        return unavailable

    current_time = _as_utc(now or datetime.now(UTC))
    try:
        with Session(engine) as session:
            active_jobs = session.execute(
                select(
                    ResearchJobRecord.state,
                    ResearchJobRecord.updated_at,
                    ResearchJobRecord.heartbeat_at,
                    ResearchJobRecord.lease_expires_at,
                ).where(
                    ResearchJobRecord.execution_mode == "simulation",
                    ResearchJobRecord.state.in_(("queued", "running", "cancel_requested")),
                )
            ).all()
    except SQLAlchemyError:
        return unavailable

    if not active_jobs:
        return ResearchQueueHealth("idle", 0, 0, 0, None)

    queued_count = 0
    running_count = 0
    stale_count = 0
    progress_times: list[datetime] = []
    for job_state, updated_at, heartbeat_at, lease_expires_at in active_jobs:
        if job_state == "queued":
            queued_count += 1
            stale = current_time - _as_utc(updated_at) > RESEARCH_QUEUE_STALE_AFTER
        else:
            running_count += 1
            heartbeat = _as_utc(heartbeat_at) if heartbeat_at is not None else None
            lease_expires = _as_utc(lease_expires_at) if lease_expires_at is not None else None
            stale = (
                heartbeat is None
                or current_time - heartbeat > RESEARCH_QUEUE_STALE_AFTER
                or lease_expires is None
                or lease_expires <= current_time
            )
            if heartbeat is not None:
                progress_times.append(heartbeat)
        if stale:
            stale_count += 1

    queue_state: ResearchQueueState
    if stale_count:
        queue_state = "stale"
    elif running_count:
        queue_state = "progressing"
    else:
        queue_state = "queued"
    last_progress = max(progress_times) if progress_times else None
    return ResearchQueueHealth(
        queue_state,
        queued_count,
        running_count,
        stale_count,
        last_progress,
    )


class WorkerStatusSettings(Protocol):
    @property
    def app_env(self) -> str: ...

    @property
    def execution_mode(self) -> str: ...

    @property
    def trading_startup_state(self) -> str: ...

    @property
    def broker_order_submission_enabled(self) -> bool: ...


def simulation_worker_status(
    settings: WorkerStatusSettings, engine: Engine | None
) -> tuple[bool, bool]:
    """Return research and paper worker availability without exposing lock data."""
    if (
        settings.app_env not in {"development", "production"}
        or settings.execution_mode != "simulation"
        or settings.trading_startup_state != "paused"
        or settings.broker_order_submission_enabled
    ):
        return False, False
    active = simulation_worker_is_active(engine)
    return active, active
