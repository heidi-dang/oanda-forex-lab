"""Worker availability checks shared by API status and job admission."""

from __future__ import annotations

from typing import Protocol

from sqlalchemy.engine import Engine

from backend.workers.lock import simulation_worker_is_active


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
