"""Backtest services that bind results to persisted experiment provenance."""

from __future__ import annotations

import json
from collections.abc import Callable
from hashlib import sha256

from sqlalchemy.orm import Session

from backend.backtesting.jobs import JobCancelled, JobInterrupted, JobTimedOut
from backend.backtesting.experiments import (
    ExperimentStateError,
    begin_trial,
    complete_trial,
    create_experiment,
    get_experiment,
)
from backend.backtesting.runner import (
    BacktestCase,
    BacktestReport,
    BacktestRequest,
    WalkForwardReport,
    _dependency_lock_hash,
    _hash_json,
    _implementation_hash,
    _trusted_build_revision,
    run_backtest,
)
from backend.domain.instruments import InstrumentSpec
from backend.market_data.schemas import CandleBatch
from backend.simulation.engine import SimulationCosts
from backend.storage.models import ResearchExperimentRecord
from backend.strategies.baselines import Strategy


def create_backtest_experiment(
    session: Session,
    *,
    owner_key: str,
    batch: CandleBatch,
    strategy: Strategy,
    instrument_spec: InstrumentSpec,
    costs: SimulationCosts,
    request: BacktestRequest,
) -> ResearchExperimentRecord:
    """Persist the exact normalized inputs that will be counted as trials."""
    configuration = _configuration(request, instrument_spec, costs)
    return create_experiment(
        session,
        owner_key=owner_key,
        dataset_hash=batch.dataset_hash,
        strategy_id=strategy.strategy_id,
        strategy_version=strategy.strategy_version,
        strategy_parameter_hash=strategy.parameter_hash,
        risk_policy_hash=request.risk_policy.policy_hash,
        costs_hash=_hash_json(costs.model_dump(mode="json")),
        implementation_hash=_implementation_hash(),
        dependency_lock_hash=_dependency_lock_hash(),
        configuration=configuration,
        code_revision=_trusted_build_revision(),
    )


def run_registered_backtest(
    session: Session,
    *,
    experiment_id: str,
    owner_key: str,
    batch: CandleBatch,
    strategy: Strategy,
    instrument_spec: InstrumentSpec,
    costs: SimulationCosts,
    request: BacktestRequest,
    checkpoint: Callable[[], None] | None = None,
    defer_success: Callable[[str, str], None] | None = None,
    job_id: str | None = None,
    lease_owner: str | None = None,
    lease_epoch: int | None = None,
) -> BacktestReport:
    """Run and persist one development attempt using registry-derived trial count."""
    experiment = get_experiment(
        session,
        experiment_id=experiment_id,
        owner_key=owner_key,
    )
    _validate_experiment_inputs(
        experiment,
        owner_key=owner_key,
        batch=batch,
        strategy=strategy,
        instrument_spec=instrument_spec,
        costs=costs,
        request=request,
    )
    input_hash = sha256(
        f"{experiment.configuration_hash}:{experiment.dataset_hash}".encode()
    ).hexdigest()
    trial = begin_trial(
        session,
        experiment_id=experiment.id,
        owner_key=owner_key,
        input_hash=input_hash,
        job_id=job_id,
        lease_owner=lease_owner,
        lease_epoch=lease_epoch,
    )
    try:
        report = run_backtest(
            batch, strategy, instrument_spec, costs, request, checkpoint=checkpoint
        )
    except JobInterrupted:
        # A graceful restart or lost lease may retry the same durable trial.
        raise
    except JobCancelled:
        complete_trial(
            session,
            trial_id=trial.id,
            owner_key=owner_key,
            state="cancelled",
        )
        raise
    except JobTimedOut:
        complete_trial(
            session,
            trial_id=trial.id,
            owner_key=owner_key,
            state="failed",
            error_code="JOB_TIMEOUT",
        )
        raise
    except Exception:
        complete_trial(
            session,
            trial_id=trial.id,
            owner_key=owner_key,
            state="failed",
            error_code="BACKTEST_FAILED",
        )
        raise
    if defer_success is None:
        complete_trial(
            session,
            trial_id=trial.id,
            owner_key=owner_key,
            state="succeeded",
            report_id=report.manifest.report_id,
        )
    else:
        defer_success(trial.id, report.manifest.report_id)
    return _attach_registry_metadata(report, trial_number=trial.trial_number)


def _validate_experiment_inputs(
    experiment: ResearchExperimentRecord,
    *,
    owner_key: str,
    batch: CandleBatch,
    strategy: Strategy,
    instrument_spec: InstrumentSpec,
    costs: SimulationCosts,
    request: BacktestRequest,
) -> None:
    if experiment.owner_key != owner_key or experiment.state != "development":
        raise ExperimentStateError("Only the owner's development experiment can run trials")
    expected_configuration = _configuration(request, instrument_spec, costs)
    encoded = json.dumps(
        expected_configuration,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )
    if (
        experiment.dataset_hash != batch.dataset_hash
        or experiment.strategy_id != strategy.strategy_id
        or experiment.strategy_version != strategy.strategy_version
        or experiment.strategy_parameter_hash != strategy.parameter_hash
        or experiment.risk_policy_hash != request.risk_policy.policy_hash
        or experiment.costs_hash != _hash_json(costs.model_dump(mode="json"))
        or experiment.implementation_hash != _implementation_hash()
        or experiment.dependency_lock_hash != _dependency_lock_hash()
        or experiment.code_revision != _trusted_build_revision()
        or experiment.configuration_json != encoded
        or experiment.configuration_hash != sha256(encoded.encode()).hexdigest()
    ):
        raise ExperimentStateError("Backtest inputs differ from the immutable experiment snapshot")


def _configuration(
    request: BacktestRequest,
    instrument_spec: InstrumentSpec,
    costs: SimulationCosts,
) -> dict[str, object]:
    return {
        "backtest_request": request.model_dump(mode="json"),
        "instrument_spec": instrument_spec.model_dump(mode="json"),
        "simulation_costs": costs.model_dump(mode="json"),
    }


def _attach_registry_metadata(report: BacktestReport, *, trial_number: int) -> BacktestReport:
    note = (
        f"Persisted experiment trial count: {trial_number}; "
        "no multiple-testing correction is applied."
    )
    split_reports = tuple(
        split.model_copy(
            update={
                "cases": tuple(_case_with_trial_count(case, note) for case in split.cases),
            }
        )
        for split in report.split_reports
    )
    walk_forward_reports = tuple(
        _walk_forward_with_trial_count(window, note) for window in report.walk_forward_reports
    )
    manifest = report.manifest.model_copy(
        update={
            "known_trial_count": trial_number,
            "code_revision": _trusted_build_revision(),
        }
    )
    return report.model_copy(
        update={
            "manifest": manifest,
            "split_reports": split_reports,
            "walk_forward_reports": walk_forward_reports,
        }
    )


def _case_with_trial_count(case: BacktestCase, note: str) -> BacktestCase:
    return case.model_copy(
        update={
            "strategy_metrics": case.strategy_metrics.model_copy(
                update={"multiple_testing_note": note}
            ),
            "no_trade_metrics": case.no_trade_metrics.model_copy(
                update={"multiple_testing_note": note}
            ),
        }
    )


def _walk_forward_with_trial_count(window: WalkForwardReport, note: str) -> WalkForwardReport:
    return window.model_copy(
        update={
            "strategy_metrics": window.strategy_metrics.model_copy(
                update={"multiple_testing_note": note}
            ),
            "no_trade_metrics": window.no_trade_metrics.model_copy(
                update={"multiple_testing_note": note}
            ),
        }
    )
