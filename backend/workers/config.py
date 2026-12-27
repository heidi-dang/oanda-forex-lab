"""Minimal environment parsing for the isolated simulation worker process."""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from backend.core.config import ExecutionMode


class WorkerConfiguration(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    database_url: SecretStr = Field(repr=False)
    execution_mode: ExecutionMode = "simulation"
    trading_startup_state: Literal["paused"] = "paused"
    broker_order_submission_enabled: bool = False

    @field_validator("database_url")
    @classmethod
    def require_postgresql_url(cls, value: SecretStr) -> SecretStr:
        parsed = urlsplit(value.get_secret_value())
        if parsed.scheme not in {"postgres", "postgresql", "postgresql+psycopg"}:
            raise ValueError("Worker requires a PostgreSQL database URL")
        if not parsed.hostname or not parsed.path.strip("/"):
            raise ValueError("Worker requires a complete PostgreSQL database URL")
        return value


def load_worker_configuration(
    environ: Mapping[str, str] | None = None,
) -> WorkerConfiguration:
    """Read only worker/database settings; never load broker or owner secrets."""
    source = os.environ if environ is None else environ
    return WorkerConfiguration.model_validate(
        {
            "database_url": source.get("DATABASE_URL"),
            "execution_mode": source.get("EXECUTION_MODE", "simulation"),
            "trading_startup_state": source.get("TRADING_STARTUP_STATE", "paused"),
            "broker_order_submission_enabled": source.get(
                "BROKER_ORDER_SUBMISSION_ENABLED", "false"
            ),
        }
    )
