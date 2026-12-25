"""Simulation-only durable job queue. Each operation owns its transaction."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import uuid4

from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.backtesting.experiments import complete_trial
from backend.storage.models import (
    ResearchExperimentRecord,
    ResearchJobRecord,
    ResearchReportRecord,
    ResearchTrialRecord,
)


class JobConflict(ValueError):
    pass


class JobLimit(ValueError):
    pass


class JobCancelled(Exception):
    """Cooperative cancellation requested by the owner."""


class JobInterrupted(Exception):
    """Worker shutdown or lease loss; the job may be retried safely."""


class JobTimedOut(Exception):
    """A bounded job exceeded its execution deadline."""


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def existing_for_key(
    db: Session, *, owner: str, key: str, request_hash: str
) -> ResearchJobRecord | None:
    key_hash = sha256(key.encode()).hexdigest()
    existing = db.scalar(
        select(ResearchJobRecord).where(
            ResearchJobRecord.owner_key == owner,
            ResearchJobRecord.execution_mode == "simulation",
            ResearchJobRecord.idempotency_key_hash == key_hash,
        )
    )
    if existing is not None and existing.request_hash != request_hash:
        raise JobConflict("Idempotency key already bound to another request")
    return existing


def ensure_owner_capacity(db: Session, *, owner: str) -> None:
    """Reject known-active work before creating a new immutable experiment."""
    if db.get_bind().dialect.name == "postgresql":
        advisory_key = int.from_bytes(sha256(owner.encode()).digest()[:8], "big", signed=True)
        db.execute(select(func.pg_advisory_xact_lock(advisory_key)))
    active_count = db.scalar(
        select(func.count(ResearchJobRecord.id)).where(
            ResearchJobRecord.owner_key == owner,
            ResearchJobRecord.execution_mode == "simulation",
            ResearchJobRecord.state.in_(["queued", "running", "cancel_requested"]),
        )
    )
    if (active_count or 0) >= 1:
        raise JobLimit("Owner research job limit reached")


def enqueue(
    db: Session, *, owner: str, experiment_id: str, key: str, request_hash: str
) -> ResearchJobRecord:
    key_hash = sha256(key.encode()).hexdigest()
    query = select(ResearchJobRecord).where(
        ResearchJobRecord.owner_key == owner,
        ResearchJobRecord.execution_mode == "simulation",
        ResearchJobRecord.idempotency_key_hash == key_hash,
    )
    existing = existing_for_key(db, owner=owner, key=key, request_hash=request_hash)
    if existing is not None:
        return existing
    if db.get_bind().dialect.name == "postgresql":
        advisory_key = int.from_bytes(sha256(owner.encode()).digest()[:8], "big", signed=True)
        db.execute(select(func.pg_advisory_xact_lock(advisory_key)))
        existing = existing_for_key(db, owner=owner, key=key, request_hash=request_hash)
        if existing is not None:
            return existing
    ensure_owner_capacity(db, owner=owner)
    if existing is None:
        experiment = db.scalar(
            select(ResearchExperimentRecord).where(
                ResearchExperimentRecord.id == experiment_id,
                ResearchExperimentRecord.owner_key == owner,
                ResearchExperimentRecord.state == "development",
            )
        )
        if experiment is None:
            raise JobConflict("Development experiment unavailable")
        now = datetime.now(UTC)
        existing = ResearchJobRecord(
            id=str(uuid4()),
            owner_key=owner,
            execution_mode="simulation",
            experiment_id=experiment_id,
            idempotency_key_hash=key_hash,
            request_hash=request_hash,
            state="queued",
            progress=0,
            stage="queued",
            created_at=now,
            updated_at=now,
        )
        db.add(existing)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            existing = db.scalar(query)
            if existing is None:
                raise
    if existing.request_hash != request_hash:
        raise JobConflict("Idempotency key already bound to another request")
    return existing


def cancel(db: Session, *, owner: str, job_id: str) -> ResearchJobRecord | None:
    row = db.scalar(
        select(ResearchJobRecord)
        .where(
            ResearchJobRecord.id == job_id,
            ResearchJobRecord.owner_key == owner,
            ResearchJobRecord.execution_mode == "simulation",
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        return None
    now = datetime.now(UTC)
    if row.state in {"queued", "running"}:
        row.cancel_requested_at = now
        row.updated_at = now
        if row.state == "queued":
            row.state = "cancelled"
            row.stage = "cancelled"
            row.completed_at = now
        else:
            row.state = "cancel_requested"
            row.stage = "cancel_requested"
    db.commit()
    return row


def claim(db: Session, *, worker: str) -> ResearchJobRecord | None:
    if db.get_bind().dialect.name not in {"postgresql", "sqlite"}:
        raise JobConflict("Worker leasing requires a transactional database")
    if not 1 <= len(worker) <= 64:
        raise JobConflict("Invalid worker identity")
    now = datetime.now(UTC)
    row = db.scalar(
        select(ResearchJobRecord)
        .where(
            ResearchJobRecord.execution_mode == "simulation",
            or_(
                ResearchJobRecord.state == "queued",
                and_(
                    ResearchJobRecord.state.in_(["running", "cancel_requested"]),
                    ResearchJobRecord.lease_expires_at <= now,
                ),
            ),
        )
        .order_by(ResearchJobRecord.created_at, ResearchJobRecord.id)
        .limit(1)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    )
    if row is None:
        db.commit()
        return None
    row.lease_epoch += 1
    row.updated_at = now
    if row.cancel_requested_at is not None or row.state == "cancel_requested":
        row.state = "cancelled"
        row.stage = "cancelled"
        row.completed_at = now
        row.lease_owner = None
        row.lease_expires_at = None
        db.commit()
        return None
    if row.attempt >= 3:
        trial = db.scalar(
            select(ResearchTrialRecord)
            .where(ResearchTrialRecord.job_id == row.id, ResearchTrialRecord.state == "started")
            .with_for_update()
        )
        if trial is not None:
            complete_trial(
                db,
                trial_id=trial.id,
                owner_key=row.owner_key,
                state="failed",
                error_code="RETRY_LIMIT_EXCEEDED",
                now=now,
                commit=False,
            )
        row.state = "failed"
        row.stage = "failed"
        row.error_code = "RETRY_LIMIT_EXCEEDED"
        row.completed_at = now
        row.lease_owner = None
        row.lease_expires_at = None
        db.commit()
        return None
    row.attempt += 1
    row.state = "running"
    row.stage = "running"
    row.progress = 0
    row.lease_owner = worker
    row.heartbeat_at = now
    row.lease_expires_at = now + timedelta(seconds=60)
    db.commit()
    return row


def heartbeat(
    db: Session,
    *,
    job_id: str,
    worker: str,
    epoch: int,
    progress: int | None = None,
    stage: str | None = None,
) -> bool:
    now = datetime.now(UTC)
    row = db.scalar(
        select(ResearchJobRecord)
        .where(
            ResearchJobRecord.id == job_id,
            ResearchJobRecord.execution_mode == "simulation",
            ResearchJobRecord.lease_owner == worker,
            ResearchJobRecord.lease_epoch == epoch,
            ResearchJobRecord.lease_expires_at > now,
            ResearchJobRecord.state.in_(["running", "cancel_requested"]),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    now = datetime.now(UTC)
    if row is None or row.lease_expires_at is None or _as_utc(row.lease_expires_at) <= now:
        db.rollback()
        return False
    if row.cancel_requested_at is not None or row.state == "cancel_requested":
        row.state = "cancelled"
        row.stage = "cancelled"
        row.completed_at = now
        row.updated_at = now
        row.lease_owner = None
        row.lease_expires_at = None
        db.commit()
        return False
    if progress is not None and not row.progress <= progress <= 99:
        db.rollback()
        raise JobConflict("Invalid job progress")
    if stage is not None and stage not in {
        "loading_inputs",
        "backtesting",
        "validating_report",
    }:
        db.rollback()
        raise JobConflict("Invalid job stage")
    if progress is not None:
        row.progress = progress
    if stage is not None:
        row.stage = stage
    row.heartbeat_at = now
    row.updated_at = now
    row.lease_expires_at = now + timedelta(seconds=60)
    db.commit()
    return True


def requeue(db: Session, *, job_id: str, worker: str, epoch: int) -> bool:
    """Release a still-owned job after graceful worker interruption."""
    now = datetime.now(UTC)
    row = db.scalar(
        select(ResearchJobRecord)
        .where(
            ResearchJobRecord.id == job_id,
            ResearchJobRecord.execution_mode == "simulation",
            ResearchJobRecord.lease_owner == worker,
            ResearchJobRecord.lease_epoch == epoch,
            ResearchJobRecord.state == "running",
            ResearchJobRecord.cancel_requested_at.is_(None),
            ResearchJobRecord.lease_expires_at > now,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        db.rollback()
        return False
    row.state = "queued"
    row.stage = "queued"
    row.progress = 0
    row.lease_owner = None
    row.lease_expires_at = None
    row.heartbeat_at = now
    row.updated_at = now
    db.commit()
    return True


def publish_report(
    db: Session,
    *,
    job_id: str,
    worker: str,
    epoch: int,
    manifest_hash: str,
    artifact_hash: str,
    metrics_json: str,
    finalize_trial: Callable[[], None] | None = None,
) -> bool:
    """Atomically publish a sealed report and complete its currently leased job."""
    if db.get_bind().dialect.name not in {"postgresql", "sqlite"}:
        raise JobConflict("Report publication requires a transactional database")
    row = db.scalar(
        select(ResearchJobRecord)
        .where(
            ResearchJobRecord.id == job_id,
            ResearchJobRecord.execution_mode == "simulation",
            ResearchJobRecord.lease_owner == worker,
            ResearchJobRecord.lease_epoch == epoch,
            ResearchJobRecord.state == "running",
            ResearchJobRecord.cancel_requested_at.is_(None),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    now = datetime.now(UTC)
    if row is None or row.lease_expires_at is None or _as_utc(row.lease_expires_at) <= now:
        db.rollback()
        return False
    if any(
        len(value) != 64 or any(char not in "0123456789abcdef" for char in value)
        for value in (manifest_hash, artifact_hash)
    ):
        db.rollback()
        raise JobConflict("Invalid report digest")
    if sha256(metrics_json.encode()).hexdigest() != artifact_hash:
        db.rollback()
        raise JobConflict("Report artifact digest mismatch")
    db.add(
        ResearchReportRecord(
            id=str(uuid4()),
            job_id=row.id,
            owner_key=row.owner_key,
            execution_mode="simulation",
            manifest_hash=manifest_hash,
            artifact_hash=artifact_hash,
            metrics_json=metrics_json,
            holdout_state="sealed",
            created_at=now,
        )
    )
    row.state = "succeeded"
    row.stage = "succeeded"
    row.progress = 100
    row.completed_at = now
    row.updated_at = now
    row.lease_owner = None
    row.lease_expires_at = None
    try:
        if finalize_trial is not None:
            finalize_trial()
        db.commit()
    except Exception:
        db.rollback()
        raise
    return True


def fail_job(
    db: Session,
    *,
    job_id: str,
    worker: str,
    epoch: int,
    error_code: str = "RESEARCH_EXECUTION_FAILED",
) -> bool:
    """Record a sanitized terminal failure only while the worker owns the lease."""
    row = db.scalar(
        select(ResearchJobRecord)
        .where(
            ResearchJobRecord.id == job_id,
            ResearchJobRecord.execution_mode == "simulation",
            ResearchJobRecord.lease_owner == worker,
            ResearchJobRecord.lease_epoch == epoch,
            ResearchJobRecord.state.in_(["running", "cancel_requested"]),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    now = datetime.now(UTC)
    if row is None or row.lease_expires_at is None or _as_utc(row.lease_expires_at) <= now:
        db.rollback()
        return False
    cancelled = row.cancel_requested_at is not None
    row.state = "cancelled" if cancelled else "failed"
    row.stage = row.state
    row.error_code = None if cancelled else error_code
    row.completed_at = now
    row.updated_at = now
    row.lease_owner = None
    row.lease_expires_at = None
    db.commit()
    return True
