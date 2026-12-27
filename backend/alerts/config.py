"""Minimal configuration for the isolated alert monitor process."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from backend.core.config import ExecutionMode, is_valid_email_address


class AlertMonitorConfiguration(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
    )

    database_url: SecretStr = Field(repr=False)
    app_env: Literal["development", "test", "production"] = "development"
    execution_mode: ExecutionMode = "simulation"
    trading_startup_state: Literal["paused"] = "paused"
    broker_order_submission_enabled: bool = False
    alerts_enabled: bool = False
    resend_api_key: SecretStr | None = Field(default=None, repr=False)
    alerts_from_email: str | None = Field(default=None, repr=False)
    alerts_to_email: str | None = Field(default=None, repr=False)

    @field_validator("database_url")
    @classmethod
    def require_postgresql_url(cls, value: SecretStr) -> SecretStr:
        parsed = urlsplit(value.get_secret_value())
        if (
            parsed.scheme not in {"postgres", "postgresql", "postgresql+psycopg"}
            or not parsed.hostname
            or not parsed.path.strip("/")
        ):
            raise ValueError("Alert monitor requires a complete PostgreSQL database URL")
        return value

    @property
    def alert_delivery_configured(self) -> bool:
        return (
            self.alerts_enabled
            and self.execution_mode == "simulation"
            and self.trading_startup_state == "paused"
            and not self.broker_order_submission_enabled
            and self.resend_api_key is not None
            and bool(self.resend_api_key.get_secret_value().strip())
            and is_valid_email_address(self.alerts_from_email)
            and is_valid_email_address(self.alerts_to_email)
        )


def load_alert_monitor_configuration(
    environ: Mapping[str, str] | None = None,
) -> AlertMonitorConfiguration:
    """Read only database, simulation safety, and Resend settings."""
    if environ is None:
        return AlertMonitorConfiguration()
    source = environ
    return AlertMonitorConfiguration.model_validate(
        {
            "database_url": source.get("DATABASE_URL"),
            "app_env": source.get("APP_ENV", "development"),
            "execution_mode": source.get("EXECUTION_MODE", "simulation"),
            "trading_startup_state": source.get("TRADING_STARTUP_STATE", "paused"),
            "broker_order_submission_enabled": source.get(
                "BROKER_ORDER_SUBMISSION_ENABLED", "false"
            ),
            "alerts_enabled": source.get("ALERTS_ENABLED", "false"),
            "resend_api_key": source.get("RESEND_API_KEY"),
            "alerts_from_email": source.get("ALERTS_FROM_EMAIL"),
            "alerts_to_email": source.get("ALERTS_TO_EMAIL"),
        }
    )
