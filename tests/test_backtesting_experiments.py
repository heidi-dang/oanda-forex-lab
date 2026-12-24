from __future__ import annotations

from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from backend.backtesting.experiments import (
    ExperimentStateError,
    RecentOwnerAuthorization,
    begin_trial,
    complete_trial,
    create_experiment,
    freeze_experiment,
    get_experiment,
    release_holdout,
    retire_experiment,
)
from backend.backtesting.service import create_backtest_experiment, run_registered_backtest
from backend.market_data.ingest import persist_candle_batch
from backend.storage.models import (
    Base,
    DatasetManifestRecord,
    HoldoutReleaseRecord,
    ResearchExperimentEventRecord,
    ResearchExperimentRecord,
    ResearchTrialRecord,
)
from tests.test_phase3_backtesting import (
    CycleStrategy,
    make_batch,
    make_costs,
    make_request,
    make_spec,
)

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
OWNER = "a" * 32
OTHER_OWNER = "c" * 32
DATASET_HASH = sha256(b"immutable-synthetic-dataset").hexdigest()


def _session() -> Session:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    session = Session(engine)
    session.add(
        DatasetManifestRecord(
            dataset_hash=DATASET_HASH,
            source="synthetic_fixture",
            instrument="EUR_USD",
            granularity="M15",
            candle_count=1,
            start_time=NOW,
            end_time=NOW,
            price_components="MBA",
            alignment_timezone="UTC",
            quality_status="complete",
            quality_flags_json='{"incomplete_candle_count":0,"price_components":"MBA","scheduled_closure_count":0,"unplanned_gap_count":0}',
            calendar_version="fx-ny-weekly-v1",
            calendar_definition_json='{"closures":[],"version":"fx-ny-weekly-v1"}',
            created_at=NOW,
        )
    )
    session.commit()
    return session


def _create(session: Session) -> ResearchExperimentRecord:
    return create_experiment(
        session,
        owner_key=OWNER,
        dataset_hash=DATASET_HASH,
        strategy_id="SYNTHETIC",
        strategy_version="1.0.0",
        strategy_parameter_hash="1" * 64,
        risk_policy_hash="2" * 64,
        costs_hash="3" * 64,
        implementation_hash="4" * 64,
        dependency_lock_hash="5" * 64,
        configuration={"z": 2, "a": {"value": "synthetic"}},
        code_revision="6" * 40,
        now=NOW,
    )


def test_trials_are_durable_monotonic_and_failed_attempts_count() -> None:
    with _session() as session:
        experiment = _create(session)
        first = begin_trial(
            session,
            experiment_id=experiment.id,
            owner_key=OWNER,
            input_hash="7" * 64,
            now=NOW,
        )
        complete_trial(
            session,
            trial_id=first.id,
            owner_key=OWNER,
            state="failed",
            error_code="SYNTHETIC_FAILURE",
            now=NOW + timedelta(seconds=1),
        )
        second = begin_trial(
            session,
            experiment_id=experiment.id,
            owner_key=OWNER,
            input_hash="8" * 64,
            now=NOW + timedelta(seconds=2),
        )
        complete_trial(
            session,
            trial_id=second.id,
            owner_key=OWNER,
            state="succeeded",
            report_id="9" * 64,
            now=NOW + timedelta(seconds=3),
        )
        stored = session.get(ResearchExperimentRecord, experiment.id)
        trials = session.scalars(
            select(ResearchTrialRecord).where(ResearchTrialRecord.experiment_id == experiment.id)
        ).all()
        events = session.scalars(
            select(ResearchExperimentEventRecord).where(
                ResearchExperimentEventRecord.experiment_id == experiment.id
            )
        ).all()

        assert stored is not None
        assert stored.trial_count == 2
        assert [trial.trial_number for trial in trials] == [1, 2]
        assert [trial.state for trial in trials] == ["failed", "succeeded"]
        assert len(events) == 5
        assert "a" in stored.configuration_json


def test_freeze_rejects_stale_versions_and_blocks_more_trials() -> None:
    with _session() as session:
        experiment = _create(session)
        trial = begin_trial(
            session,
            experiment_id=experiment.id,
            owner_key=OWNER,
            input_hash="7" * 64,
            now=NOW,
        )
        complete_trial(
            session,
            trial_id=trial.id,
            owner_key=OWNER,
            state="failed",
            error_code="SYNTHETIC_FAILURE",
            now=NOW + timedelta(seconds=1),
        )
        with pytest.raises(ExperimentStateError, match="changed"):
            freeze_experiment(
                session,
                experiment_id=experiment.id,
                owner_key=OWNER,
                expected_version=1,
                now=NOW + timedelta(seconds=2),
            )

        stored = session.get(ResearchExperimentRecord, experiment.id)
        assert stored is not None
        frozen = freeze_experiment(
            session,
            experiment_id=experiment.id,
            owner_key=OWNER,
            expected_version=stored.version,
            now=NOW + timedelta(seconds=2),
        )
        assert frozen.state == "frozen"
        assert frozen.trial_count == 1
        with pytest.raises(ExperimentStateError, match="development"):
            begin_trial(
                session,
                experiment_id=experiment.id,
                owner_key=OWNER,
                input_hash="8" * 64,
                now=NOW + timedelta(seconds=3),
            )


def test_holdout_release_requires_recent_owner_auth_and_is_one_time() -> None:
    with _session() as session:
        experiment = _create(session)
        with pytest.raises(ExperimentStateError, match="frozen"):
            release_holdout(
                session,
                experiment_id=experiment.id,
                authorization=RecentOwnerAuthorization(
                    owner_key=OWNER,
                    auth_session_id="b" * 36,
                    authenticated_at=NOW,
                ),
                now=NOW,
            )
        trial = begin_trial(
            session,
            experiment_id=experiment.id,
            owner_key=OWNER,
            input_hash="7" * 64,
            now=NOW,
        )
        complete_trial(
            session,
            trial_id=trial.id,
            owner_key=OWNER,
            state="failed",
            error_code="SYNTHETIC_FAILURE",
            now=NOW + timedelta(seconds=1),
        )
        stored = session.get(ResearchExperimentRecord, experiment.id)
        assert stored is not None
        freeze_experiment(
            session,
            experiment_id=experiment.id,
            owner_key=OWNER,
            expected_version=stored.version,
            now=NOW + timedelta(seconds=2),
        )

        with pytest.raises(ExperimentStateError, match="not found"):
            release_holdout(
                session,
                experiment_id=experiment.id,
                authorization=RecentOwnerAuthorization(
                    owner_key=OTHER_OWNER,
                    auth_session_id="b" * 36,
                    authenticated_at=NOW + timedelta(seconds=3),
                ),
                now=NOW + timedelta(seconds=3),
            )
        with pytest.raises(ExperimentStateError, match="Recent"):
            release_holdout(
                session,
                experiment_id=experiment.id,
                authorization=RecentOwnerAuthorization(
                    owner_key=OWNER,
                    auth_session_id="b" * 36,
                    authenticated_at=NOW - timedelta(minutes=6),
                ),
                now=NOW,
            )

        authorization = RecentOwnerAuthorization(
            owner_key=OWNER,
            auth_session_id="b" * 36,
            authenticated_at=NOW + timedelta(seconds=3),
        )
        release = release_holdout(
            session,
            experiment_id=experiment.id,
            authorization=authorization,
            now=NOW + timedelta(seconds=3),
        )
        assert release.owner_key == OWNER
        assert session.scalar(select(func.count()).select_from(HoldoutReleaseRecord)) == 1
        assert session.get(ResearchExperimentRecord, experiment.id).state == "released"
        with pytest.raises(ExperimentStateError, match="frozen"):
            release_holdout(
                session,
                experiment_id=experiment.id,
                authorization=authorization,
                now=NOW + timedelta(seconds=4),
            )


def test_retirement_is_persistent_and_config_is_canonical() -> None:
    with _session() as session:
        first = _create(session)
        second = create_experiment(
            session,
            owner_key=OWNER,
            dataset_hash=DATASET_HASH,
            strategy_id="SYNTHETIC",
            strategy_version="1.0.0",
            strategy_parameter_hash="1" * 64,
            risk_policy_hash="2" * 64,
            costs_hash="3" * 64,
            implementation_hash="4" * 64,
            dependency_lock_hash="5" * 64,
            configuration={"a": {"value": "synthetic"}, "z": 2},
            code_revision="6" * 40,
            now=NOW,
        )
        assert first.configuration_hash == second.configuration_hash
        retired = retire_experiment(
            session,
            experiment_id=first.id,
            owner_key=OWNER,
            now=NOW + timedelta(seconds=1),
        )
        assert retired.state == "retired"
        with pytest.raises(ExperimentStateError, match="already retired"):
            retire_experiment(
                session,
                experiment_id=first.id,
                owner_key=OWNER,
                now=NOW + timedelta(seconds=2),
            )


def test_registered_backtests_use_persisted_trial_count_and_frozen_inputs() -> None:
    with _session() as session:
        batch = make_batch(120)
        strategy = CycleStrategy()
        instrument_spec = make_spec()
        costs = make_costs()
        request = make_request()
        persist_candle_batch(session, batch)
        experiment = create_backtest_experiment(
            session,
            owner_key=OWNER,
            batch=batch,
            strategy=strategy,
            instrument_spec=instrument_spec,
            costs=costs,
            request=request,
        )

        first = run_registered_backtest(
            session,
            experiment_id=experiment.id,
            owner_key=OWNER,
            batch=batch,
            strategy=strategy,
            instrument_spec=instrument_spec,
            costs=costs,
            request=request,
        )
        second = run_registered_backtest(
            session,
            experiment_id=experiment.id,
            owner_key=OWNER,
            batch=batch,
            strategy=strategy,
            instrument_spec=instrument_spec,
            costs=costs,
            request=request,
        )
        stored = get_experiment(session, experiment_id=experiment.id, owner_key=OWNER)
        assert first.manifest.known_trial_count == 1
        assert second.manifest.known_trial_count == 2
        assert "Persisted experiment trial count: 2" in (
            second.split_reports[0].cases[0].strategy_metrics.multiple_testing_note
        )
        assert stored.trial_count == 2
        frozen = freeze_experiment(
            session,
            experiment_id=experiment.id,
            owner_key=OWNER,
            expected_version=stored.version,
        )
        assert frozen.state == "frozen"
        with pytest.raises(ExperimentStateError, match="development experiment"):
            run_registered_backtest(
                session,
                experiment_id=experiment.id,
                owner_key=OWNER,
                batch=batch,
                strategy=strategy,
                instrument_spec=instrument_spec,
                costs=costs,
                request=request,
            )
