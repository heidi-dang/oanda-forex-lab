"""CLI entry point for the supervised, simulation-only worker."""

from __future__ import annotations

import logging
import signal
from threading import Event

from pydantic import ValidationError

from backend.storage.database import create_database_engine_from_url
from backend.workers.config import load_worker_configuration
from backend.workers.lock import WorkerAlreadyRunning, WorkerLockError
from backend.workers.runner import (
    WorkerStartupError,
    WorkerStoppedUnexpectedly,
    run_simulation_worker,
)

logger = logging.getLogger(__name__)


def main() -> int:
    try:
        settings = load_worker_configuration()
    except ValidationError:
        logger.error("Worker configuration is incomplete or unsafe")
        return 2
    shutdown = Event()
    signal.signal(signal.SIGINT, lambda _signum, _frame: shutdown.set())
    signal.signal(signal.SIGTERM, lambda _signum, _frame: shutdown.set())
    engine = None
    try:
        engine = create_database_engine_from_url(settings.database_url)
        run_simulation_worker(settings, engine, shutdown)
    except WorkerAlreadyRunning:
        logger.error("Another simulation worker already owns the worker lock")
        return 2
    except (WorkerStartupError, WorkerLockError, WorkerStoppedUnexpectedly):
        logger.error("Simulation worker could not start safely")
        return 2
    except Exception:
        logger.error("Simulation worker could not start safely")
        return 2
    finally:
        if engine is not None:
            engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
