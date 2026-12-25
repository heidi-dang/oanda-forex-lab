"""Durable research trials and one-time holdout-release authorization."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any, Literal
from uuid import uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.storage.models import (
    DatasetManifestRecord,
    HoldoutReleaseRecord,
    ResearchExperimentEventRecord,
    ResearchExperimentRecord,
    ResearchJobRecord,
    ResearchTrialRecord,
)

HASH_PATTERN = re.compile(r"^[a-f0-9]{64}$")
OWNER_PATTERN = re.compile(r"^(?:[a-f0-9]{32}|owner)$")
CODE_REVISION_PATTERN = re.compile(r"^[a-f0-9]{40}$")
RECENT_AUTH_MAX_AGE = timedelta(minutes=5)


class ExperimentStateError(ValueError):
    """A requested research lifecycle transition is not permitted."""


class RecentOwnerAuthorization(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    owner_key: str = Field(pattern=OWNER_PATTERN.pattern)
    auth_session_id: str = Field(min_length=1, max_length=36)
    authenticated_at: AwareDatetime


def create_experiment(
    session: Session,
    *,
    owner_key: str,
    dataset_hash: str,
    strategy_id: str,
    strategy_version: str,
    strategy_parameter_hash: str,
    risk_policy_hash: str,
    costs_hash: str,
    implementation_hash: str,
    dependency_lock_hash: str,
    configuration: Mapping[str, Any],
    code_revision: str | None = None,
    now: datetime | None = None,
) -> ResearchExperimentRecord:
    """Create an immutable, content-addressed development experiment."""
    if not OWNER_PATTERN.fullmatch(owner_key):
        raise ValueError("Experiment owner key is invalid")
    for name, value in (
        ("dataset hash", dataset_hash),
        ("strategy parameter hash", strategy_parameter_hash),
        ("risk policy hash", risk_policy_hash),
        ("costs hash", costs_hash),
        ("implementation hash", implementation_hash),
        ("dependency lock hash", dependency_lock_hash),
    ):
        _require_hash(value, name)
    if code_revision is not None and not CODE_REVISION_PATTERN.fullmatch(code_revision):
        raise ValueError("Code revision must be a trusted 40-character lowercase commit")
    if not strategy_id or len(strategy_id) > 64 or not strategy_version:
        raise ValueError("Strategy identity and version are required")
    if session.get(DatasetManifestRecord, dataset_hash) is None:
        raise ExperimentStateError("Dataset manifest must be persisted before experiment creation")
    try:
        configuration_json = json.dumps(
            configuration,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )
    except (TypeError, ValueError):
        raise ValueError("Experiment configuration must be canonical JSON data") from None
    instant = _utc_now(now)
    experiment = ResearchExperimentRecord(
        id=str(uuid4()),
        owner_key=owner_key,
        state="development",
        dataset_hash=dataset_hash,
        strategy_id=strategy_id,
        strategy_version=strategy_version,
        strategy_parameter_hash=strategy_parameter_hash,
        risk_policy_hash=risk_policy_hash,
        costs_hash=costs_hash,
        code_revision=code_revision,
        implementation_hash=implementation_hash,
        dependency_lock_hash=dependency_lock_hash,
        configuration_hash=sha256(configuration_json.encode()).hexdigest(),
        configuration_json=configuration_json,
        trial_count=0,
        version=1,
        created_at=instant,
    )
    try:
        session.add(experiment)
        session.flush()
        _event(session, experiment, "created", owner_key, instant, {"version": 1})
        session.commit()
    except Exception:
        session.rollback()
        raise
    return experiment


def get_experiment(
    session: Session,
    *,
    experiment_id: str,
    owner_key: str,
) -> ResearchExperimentRecord:
    """Load one experiment only for its persisted owner."""
    return _owned_experiment(
        session,
        experiment_id=experiment_id,
        owner_key=owner_key,
        lock=False,
    )


def begin_trial(
    session: Session,
    *,
    experiment_id: str,
    owner_key: str,
    input_hash: str,
    job_id: str | None = None,
    lease_owner: str | None = None,
    lease_epoch: int | None = None,
    now: datetime | None = None,
) -> ResearchTrialRecord:
    """Atomically allocate and persist the next development trial number."""
    _require_hash(input_hash, "trial input hash")
    instant = _utc_now(now)
    try:
        if job_id is not None:
            if lease_owner is None or lease_epoch is None:
                raise ExperimentStateError("A durable trial requires an active worker lease")
            job = session.scalar(
                select(ResearchJobRecord)
                .where(
                    ResearchJobRecord.id == job_id,
                    ResearchJobRecord.owner_key == owner_key,
                    ResearchJobRecord.execution_mode == "simulation",
                    ResearchJobRecord.experiment_id == experiment_id,
                    ResearchJobRecord.state == "running",
                    ResearchJobRecord.lease_owner == lease_owner,
                    ResearchJobRecord.lease_epoch == lease_epoch,
                    ResearchJobRecord.lease_expires_at > instant,
                    ResearchJobRecord.cancel_requested_at.is_(None),
                )
                .with_for_update()
            )
            if job is None:
                raise ExperimentStateError("The research job lease is no longer active")
        experiment = _owned_experiment(
            session, experiment_id=experiment_id, owner_key=owner_key, lock=True
        )
        if experiment.state != "development":
            raise ExperimentStateError("Trials can only be added to a development experiment")
        if job_id is not None:
            existing = session.scalar(
                select(ResearchTrialRecord)
                .where(ResearchTrialRecord.job_id == job_id)
                .with_for_update()
            )
            if existing is not None:
                if existing.experiment_id != experiment.id or existing.state != "started":
                    raise ExperimentStateError("The durable job trial is not resumable")
                session.commit()
                return existing
        experiment.trial_count += 1
        experiment.version += 1
        trial = ResearchTrialRecord(
            id=str(uuid4()),
            experiment_id=experiment.id,
            job_id=job_id,
            trial_number=experiment.trial_count,
            state="started",
            input_hash=input_hash,
            created_at=instant,
        )
        session.add(trial)
        _event(
            session,
            experiment,
            "trial_started",
            owner_key,
            instant,
            {"trial_number": trial.trial_number, "input_hash": input_hash},
        )
        session.commit()
    except Exception:
        session.rollback()
        raise
    return trial


def complete_trial(
    session: Session,
    *,
    trial_id: str,
    owner_key: str,
    state: Literal["succeeded", "failed", "cancelled"],
    now: datetime | None = None,
    report_id: str | None = None,
    error_code: str | None = None,
    commit: bool = True,
) -> ResearchTrialRecord:
    """Finalize a started trial without erasing failed or cancelled attempts."""
    instant = _utc_now(now)
    try:
        trial = session.get(ResearchTrialRecord, trial_id)
        if trial is None:
            raise ExperimentStateError("Research trial was not found")
        experiment = _owned_experiment(
            session,
            experiment_id=trial.experiment_id,
            owner_key=owner_key,
            lock=True,
        )
        # The trial may have changed while waiting for the experiment lock.
        session.refresh(trial)
        if experiment.state != "development" or trial.state != "started":
            raise ExperimentStateError("Only a started development trial can be finalized")
        if state == "succeeded":
            if report_id is None or not HASH_PATTERN.fullmatch(report_id):
                raise ValueError("A successful trial requires a report hash")
            if error_code is not None:
                raise ValueError("A successful trial cannot include an error code")
        elif report_id is not None:
            raise ValueError("A failed or cancelled trial cannot include a report hash")
        if error_code is not None and not re.fullmatch(r"[A-Z0-9_]{1,64}", error_code):
            raise ValueError("Trial error code is invalid")
        trial.state = state
        trial.report_id = report_id
        trial.error_code = error_code
        trial.completed_at = instant
        experiment.version += 1
        _event(
            session,
            experiment,
            f"trial_{state}",
            owner_key,
            instant,
            {"trial_number": trial.trial_number, "error_code": error_code},
        )
        if commit:
            session.commit()
        else:
            session.flush()
    except Exception:
        session.rollback()
        raise
    return trial


def freeze_experiment(
    session: Session,
    *,
    experiment_id: str,
    owner_key: str,
    expected_version: int,
    now: datetime | None = None,
) -> ResearchExperimentRecord:
    """Freeze strategy, data, policy, costs, code, and trial-count provenance."""
    instant = _utc_now(now)
    try:
        experiment = _owned_experiment(
            session, experiment_id=experiment_id, owner_key=owner_key, lock=True
        )
        if experiment.state != "development":
            raise ExperimentStateError("Only a development experiment can be frozen")
        if experiment.version != expected_version:
            raise ExperimentStateError("Experiment changed; reload it before freezing")
        if experiment.trial_count < 1:
            raise ExperimentStateError("At least one persisted trial is required before freezing")
        if session.scalar(
            select(ResearchTrialRecord.id).where(
                ResearchTrialRecord.experiment_id == experiment.id,
                ResearchTrialRecord.state == "started",
            )
        ):
            raise ExperimentStateError("All started trials must finish before freezing")
        experiment.state = "frozen"
        experiment.frozen_at = instant
        experiment.version += 1
        _event(
            session,
            experiment,
            "frozen",
            owner_key,
            instant,
            {
                "version": experiment.version,
                "trial_count": experiment.trial_count,
                "configuration_hash": experiment.configuration_hash,
            },
        )
        session.commit()
    except Exception:
        session.rollback()
        raise
    return experiment


def release_holdout(
    session: Session,
    *,
    experiment_id: str,
    authorization: RecentOwnerAuthorization,
    now: datetime | None = None,
) -> HoldoutReleaseRecord:
    """Record exactly one recent-owner-authorized release for a frozen experiment."""
    instant = _utc_now(now)
    authenticated_at = authorization.authenticated_at.astimezone(UTC)
    if authenticated_at > instant + timedelta(seconds=30):
        raise ExperimentStateError("Recent authentication time is invalid")
    if instant - authenticated_at > RECENT_AUTH_MAX_AGE:
        raise ExperimentStateError("Recent owner authentication is required")
    try:
        experiment = _owned_experiment(
            session,
            experiment_id=experiment_id,
            owner_key=authorization.owner_key,
            lock=True,
        )
        if experiment.state != "frozen":
            raise ExperimentStateError("Only a frozen experiment may release its holdout")
        if experiment.holdout_released_at is not None:
            raise ExperimentStateError("This experiment's holdout was already released")
        release = HoldoutReleaseRecord(
            id=str(uuid4()),
            experiment_id=experiment.id,
            owner_key=authorization.owner_key,
            auth_session_id=authorization.auth_session_id,
            authenticated_at=authenticated_at,
            released_at=instant,
        )
        experiment.state = "released"
        experiment.holdout_released_at = instant
        experiment.version += 1
        session.add(release)
        _event(
            session,
            experiment,
            "holdout_released",
            authorization.owner_key,
            instant,
            {
                "auth_session_id": authorization.auth_session_id,
                "authenticated_at": authenticated_at.isoformat(),
            },
        )
        session.commit()
    except Exception:
        session.rollback()
        raise
    return release


def retire_experiment(
    session: Session,
    *,
    experiment_id: str,
    owner_key: str,
    now: datetime | None = None,
) -> ResearchExperimentRecord:
    """Retire an experiment without permitting its frozen inputs to be edited."""
    instant = _utc_now(now)
    try:
        experiment = _owned_experiment(
            session, experiment_id=experiment_id, owner_key=owner_key, lock=True
        )
        if experiment.state == "retired":
            raise ExperimentStateError("Experiment is already retired")
        if session.scalar(
            select(ResearchTrialRecord.id).where(
                ResearchTrialRecord.experiment_id == experiment.id,
                ResearchTrialRecord.state == "started",
            )
        ):
            raise ExperimentStateError("Started trials must finish before retirement")
        experiment.state = "retired"
        experiment.retired_at = instant
        experiment.version += 1
        _event(session, experiment, "retired", owner_key, instant, {"version": experiment.version})
        session.commit()
    except Exception:
        session.rollback()
        raise
    return experiment


def _owned_experiment(
    session: Session,
    *,
    experiment_id: str,
    owner_key: str,
    lock: bool,
) -> ResearchExperimentRecord:
    if not OWNER_PATTERN.fullmatch(owner_key):
        raise ValueError("Experiment owner key is invalid")
    query = select(ResearchExperimentRecord).where(
        ResearchExperimentRecord.id == experiment_id,
        ResearchExperimentRecord.owner_key == owner_key,
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    experiment = session.scalar(query)
    if experiment is None:
        raise ExperimentStateError("Research experiment was not found")
    return experiment


def _event(
    session: Session,
    experiment: ResearchExperimentRecord,
    event_type: str,
    owner_key: str,
    created_at: datetime,
    context: Mapping[str, Any],
) -> None:
    session.add(
        ResearchExperimentEventRecord(
            id=str(uuid4()),
            experiment_id=experiment.id,
            actor_owner_key=owner_key,
            event_type=event_type,
            context_json=json.dumps(
                context,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
                allow_nan=False,
            ),
            created_at=created_at,
        )
    )


def _require_hash(value: str, label: str) -> None:
    if not HASH_PATTERN.fullmatch(value):
        raise ValueError(f"{label.capitalize()} must be a lowercase SHA-256 digest")


def _utc_now(value: datetime | None) -> datetime:
    instant = value or datetime.now(UTC)
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise ValueError("Lifecycle timestamps must be timezone-aware")
    return instant.astimezone(UTC)
