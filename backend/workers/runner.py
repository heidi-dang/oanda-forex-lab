"""Supervise the single simulation-only research and paper worker process."""

from __future__ import annotations

from threading import Event, Thread
from typing import Protocol
from uuid import uuid4

from sqlalchemy import Engine, inspect
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from backend.backtesting.worker import run_worker
from backend.core.config import ExecutionMode, StartupState
from backend.paper.service import recover_running_paper_portfolios
from backend.paper.worker import run_paper_worker
from backend.storage.database import create_session_factory
from backend.workers.lock import (
    SIMULATION_WORKER_LOCK_KEY,
    WorkerAlreadyRunning,
    WorkerLease,
)

REQUIRED_RESEARCH_TABLES = {
    "research_jobs",
    "research_experiments",
    "research_trials",
    "research_reports",
    "dataset_manifests",
    "dataset_candles",
    "strategy_versions",
    "risk_policy_versions",
}
REQUIRED_PAPER_TABLES = {
    "paper_portfolios",
    "paper_ledger_events",
    "paper_position_lots",
    "paper_equity_snapshots",
    "paper_risk_decisions",
    "paper_audit_events",
}


class WorkerStartupError(RuntimeError):
    """The simulation worker cannot start with the current configuration."""


class WorkerStoppedUnexpectedly(RuntimeError):
    """A child worker exited before the supervisor requested shutdown."""


class WorkerSafetySettings(Protocol):
    execution_mode: ExecutionMode
    trading_startup_state: StartupState
    broker_order_submission_enabled: bool


def validate_worker_settings(settings: WorkerSafetySettings) -> None:
    """Reject any configuration that could make this a broker worker."""
    if (
        settings.execution_mode != "simulation"
        or settings.trading_startup_state != "paused"
        or settings.broker_order_submission_enabled
    ):
        raise WorkerStartupError("Worker requires paused simulation mode with submissions disabled")


def _validate_schema(engine: Engine) -> None:
    try:
        inspector = inspect(engine)
        available = set(inspector.get_table_names())
        if not REQUIRED_RESEARCH_TABLES.issubset(available):
            raise WorkerStartupError("Research worker database schema is incomplete")
        if not REQUIRED_PAPER_TABLES.issubset(available):
            raise WorkerStartupError("Paper worker database schema is incomplete")
        trial_columns = {column["name"] for column in inspector.get_columns("research_trials")}
        portfolio_columns = {column["name"] for column in inspector.get_columns("paper_portfolios")}
        if "job_id" not in trial_columns:
            raise WorkerStartupError("Research worker database schema is incomplete")
        if not {"research_report_id", "case_key", "replay_event_count"} <= portfolio_columns:
            raise WorkerStartupError("Paper worker database schema is incomplete")
    except SQLAlchemyError:
        raise WorkerStartupError("Worker database schema could not be verified") from None


def run_simulation_worker(
    settings: WorkerSafetySettings,
    engine: Engine | None,
    shutdown: Event,
    *,
    poll_interval: float = 0.5,
    lock_key: int = SIMULATION_WORKER_LOCK_KEY,
) -> None:
    """Run both simulation workers under one crash-released PostgreSQL lock."""
    validate_worker_settings(settings)
    if engine is None or engine.dialect.name != "postgresql":
        raise WorkerStartupError("Simulation worker requires a PostgreSQL database")
    if poll_interval <= 0:
        raise ValueError("Worker polling interval must be positive")
    _validate_schema(engine)
    sessions: sessionmaker[Session] | None = create_session_factory(engine)
    if sessions is None:
        raise WorkerStartupError("Simulation worker database is unavailable")
    lease = WorkerLease.try_acquire(engine, lock_key=lock_key)
    if lease is None:
        raise WorkerAlreadyRunning("Another simulation worker is already active")

    research_shutdown = Event()
    paper_shutdown = Event()
    research_thread: Thread | None = None
    paper_thread: Thread | None = None
    try:
        with sessions() as db:
            recover_running_paper_portfolios(db)
        research_thread = Thread(
            target=run_worker,
            kwargs={
                "sessions": sessions,
                "worker": f"research-{uuid4().hex}",
                "shutdown": research_shutdown,
            },
            name="simulation-research-worker",
            daemon=True,
        )
        paper_thread = Thread(
            target=run_paper_worker,
            kwargs={"sessions": sessions, "shutdown": paper_shutdown},
            name="simulation-paper-worker",
            daemon=True,
        )
        research_thread.start()
        paper_thread.start()

        while not shutdown.wait(poll_interval):
            if not lease.is_healthy():
                shutdown.set()
                break
            if not research_thread.is_alive() or not paper_thread.is_alive():
                raise WorkerStoppedUnexpectedly("A simulation worker thread stopped")
    finally:
        research_shutdown.set()
        paper_shutdown.set()
        for thread in (research_thread, paper_thread):
            if thread is not None and thread.ident is not None:
                thread.join(timeout=20)
        # Do not allow a second process to start while a child can still touch data.
        while any(
            thread is not None and thread.is_alive() for thread in (research_thread, paper_thread)
        ):
            if not lease.is_healthy():
                shutdown.set()
            shutdown.wait(0.1)
        lease.release()
