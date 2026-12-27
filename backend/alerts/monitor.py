"""Standalone monitor for simulation-worker readiness and alert delivery."""

from __future__ import annotations

import logging
from datetime import datetime
from threading import Event

from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from backend.alerts.config import AlertMonitorConfiguration
from backend.alerts.delivery import (
    ALERT_MONITOR_LOCK_KEY,
    AlertTransport,
    DispatchResult,
    dispatch_one,
    observe_worker_state,
)
from backend.workers.health import simulation_worker_status
from backend.workers.lock import WorkerAlreadyRunning, WorkerLease

logger = logging.getLogger(__name__)


def monitor_once(
    configuration: AlertMonitorConfiguration,
    engine: Engine,
    *,
    transport: AlertTransport | None = None,
    now: datetime | None = None,
) -> DispatchResult:
    """Observe worker readiness, persist transitions, and deliver one due alert."""
    research_ready, paper_ready = simulation_worker_status(configuration, engine)
    observe_worker_state(
        engine,
        available=research_ready and paper_ready,
        now=now,
    )
    return dispatch_one(
        engine,
        configuration,
        transport=transport,
        now=now,
    )


def run_alert_monitor(
    configuration: AlertMonitorConfiguration,
    engine: Engine,
    shutdown: Event,
    *,
    poll_interval: float = 5.0,
) -> None:
    """Run the single PostgreSQL-backed monitor outside autoscale API processes."""
    if (
        configuration.execution_mode != "simulation"
        or configuration.trading_startup_state != "paused"
        or configuration.broker_order_submission_enabled
    ):
        raise ValueError("Alert monitor requires paused simulation mode")
    if engine.dialect.name != "postgresql":
        raise ValueError("Alert monitor requires PostgreSQL")
    if poll_interval <= 0:
        raise ValueError("Alert monitor polling interval must be positive")

    lease = WorkerLease.try_acquire(engine, lock_key=ALERT_MONITOR_LOCK_KEY)
    if lease is None:
        raise WorkerAlreadyRunning("Another alert monitor is already active")
    try:
        while not shutdown.is_set():
            try:
                monitor_once(configuration, engine)
            except SQLAlchemyError:
                logger.warning("Alert monitor database check failed")
            except Exception:
                logger.warning("Alert monitor iteration failed safely")
            if shutdown.wait(poll_interval):
                break
            if not lease.is_healthy():
                logger.error("Alert monitor lock was lost; stopping")
                break
    finally:
        lease.release()
