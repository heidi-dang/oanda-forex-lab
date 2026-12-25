"""Single-job offline research worker; no broker transport dependencies."""

from __future__ import annotations

import json
from hashlib import sha256
from threading import Event, Thread
from time import monotonic

from sqlalchemy.orm import Session, sessionmaker

from backend.backtesting.experiments import complete_trial
from backend.backtesting.inputs import load_registered_inputs
from backend.backtesting.jobs import claim, fail_job, heartbeat, publish_report
from backend.backtesting.service import run_registered_backtest


def run_worker(
    sessions: sessionmaker[Session], *, worker: str, shutdown: Event
) -> None:
    """Poll the offline queue until the supervisor requests shutdown."""
    while not shutdown.is_set():
        if not run_one_job(sessions, worker=worker, shutdown=shutdown):
            shutdown.wait(1)


def run_one_job(
    sessions: sessionmaker[Session], *, worker: str, shutdown: Event | None = None
) -> bool:
    """Process one leased job; expired or cancelled leases cannot publish."""
    if shutdown is not None and shutdown.is_set():
        return False
    with sessions() as db:
        job = claim(db, worker=worker)
        if job is None:
            return False
        job_id, epoch = job.id, job.lease_epoch
        owner, experiment_id = job.owner_key, job.experiment_id
    stop = Event()
    lost = Event()

    def renew() -> None:
        while not stop.wait(15):
            try:
                with sessions() as db:
                    if not heartbeat(db, job_id=job_id, worker=worker, epoch=epoch):
                        lost.set()
                        return
            except Exception:
                lost.set()
                return

    renewal = Thread(target=renew, daemon=True)
    renewal.start()
    try:
        return _execute_job(
            sessions,
            worker=worker,
            job_id=job_id,
            epoch=epoch,
            owner=owner,
            experiment_id=experiment_id,
            lost=lost,
            shutdown=shutdown,
        )
    except Exception:
        with sessions() as db:
            fail_job(db, job_id=job_id, worker=worker, epoch=epoch)
        return False
    finally:
        stop.set()
        renewal.join(timeout=5)


def _execute_job(
    sessions: sessionmaker[Session],
    *,
    worker: str,
    job_id: str,
    epoch: int,
    owner: str,
    experiment_id: str,
    lost: Event,
    shutdown: Event | None = None,
) -> bool:
    deadline = monotonic() + 900
    pending_trial: list[tuple[str, str]] = []

    def defer_success(trial_id: str, report_id: str) -> None:
        pending_trial.append((trial_id, report_id))

    def checkpoint() -> None:
        if (
            lost.is_set()
            or monotonic() >= deadline
            or (shutdown is not None and shutdown.is_set())
        ):
            raise RuntimeError("Research execution interrupted")

    with sessions() as db:
        inputs = load_registered_inputs(db, owner_key=owner, experiment_id=experiment_id)
    with sessions() as db:
        if not heartbeat(db, job_id=job_id, worker=worker, epoch=epoch, progress=10):
            return False
    with sessions() as db:
        report = run_registered_backtest(
            db,
            experiment_id=experiment_id,
            owner_key=owner,
            batch=inputs.batch,
            strategy=inputs.strategy,
            instrument_spec=inputs.instrument,
            costs=inputs.costs,
            request=inputs.request,
            checkpoint=checkpoint,
            defer_success=defer_success,
        )
    if lost.is_set():
        return False
    with sessions() as db:
        if not heartbeat(db, job_id=job_id, worker=worker, epoch=epoch, progress=90):
            return False
        if report.holdout_disclosure != "sealed" or report.manifest.holdout_inspected:
            raise ValueError("Unsealed research report")
        for split in report.split_reports:
            if not split.visible and split.cases:
                raise ValueError("Hidden split contains results")
            for case in split.cases:
                if not case.strategy_accounting.passed or not case.no_trade_accounting.passed:
                    raise ValueError("Research accounting verification failed")
        artifact = json.dumps(
            report.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        manifest = json.dumps(
            report.manifest.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        trial_id, report_id = pending_trial[0]

        def finalize_trial() -> None:
            complete_trial(
                db,
                trial_id=trial_id,
                owner_key=owner,
                state="succeeded",
                report_id=report_id,
                commit=False,
            )

        checkpoint()
        return publish_report(
            db,
            job_id=job_id,
            worker=worker,
            epoch=epoch,
            manifest_hash=sha256(manifest.encode()).hexdigest(),
            artifact_hash=sha256(artifact.encode()).hexdigest(),
            metrics_json=artifact,
            finalize_trial=finalize_trial,
        )
