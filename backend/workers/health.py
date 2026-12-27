"""Worker availability checks shared by API status and job admission."""

from __future__ import annotations

from sqlalchemy.engine import Engine

from backend.core.config import Settings
from backend.workers.lock import simulation_worker_is_active


def simulation_worker_status(settings: Settings, engine: Engine | None) -> tuple[bool, bool]:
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
