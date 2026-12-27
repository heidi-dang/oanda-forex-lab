"""Validated environment configuration with fail-closed trading defaults."""

from __future__ import annotations

import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ExecutionMode = Literal["simulation", "practice"]
StartupState = Literal["paused"]
OANDA_PRACTICE_REST_ORIGIN = "https://api-fxpractice.oanda.com"
OANDA_PRACTICE_STREAM_ORIGIN = "https://stream-fxpractice.oanda.com"
_EMAIL_ADDRESS = re.compile(r"^[^@\s<>]+@[^@\s<>]+\.[A-Za-z0-9-]{2,}$")


def is_valid_email_address(value: str | None) -> bool:
    return value is not None and _EMAIL_ADDRESS.fullmatch(value) is not None


class Settings(BaseSettings):
    """Application settings. Broker credentials are write-only secrets."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
    )

    app_env: Literal["development", "test", "production"] = "development"
    execution_mode: ExecutionMode = "simulation"
    trading_startup_state: StartupState = "paused"
    broker_order_submission_enabled: bool = False
    practice_order_submission_approved: bool = False
    practice_account_is_dedicated: bool = False
    practice_client_extensions_supported: bool = False
    oanda_practice_token: SecretStr | None = Field(default=None, repr=False)
    oanda_practice_account_id: SecretStr | None = Field(default=None, repr=False)
    practice_account_hash_key: SecretStr | None = Field(default=None, repr=False)
    database_url: SecretStr | None = Field(default=None, repr=False)
    resend_api_key: SecretStr | None = Field(default=None, repr=False)
    alerts_from_email: str | None = Field(default=None, repr=False)
    alerts_to_email: str | None = Field(default=None, repr=False)
    alerts_enabled: bool = False
    session_secret: SecretStr | None = Field(default=None, repr=False)
    owner_password_hash: SecretStr | None = Field(default=None, repr=False)
    owner_setup_token: SecretStr | None = Field(default=None, repr=False)
    app_public_origin: str | None = None
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    @model_validator(mode="after")
    def enforce_safe_startup(self) -> Settings:
        if self.session_secret is not None and len(self.session_secret.get_secret_value()) < 32:
            raise ValueError("SESSION_SECRET must contain at least 32 characters")
        if (
            self.owner_setup_token is not None
            and len(self.owner_setup_token.get_secret_value()) < 32
        ):
            raise ValueError("OWNER_SETUP_TOKEN must contain at least 32 characters")
        if (
            self.practice_account_hash_key is not None
            and len(self.practice_account_hash_key.get_secret_value()) < 32
        ):
            raise ValueError("PRACTICE_ACCOUNT_HASH_KEY must contain at least 32 characters")
        if self.app_public_origin is not None:
            parsed = urlsplit(self.app_public_origin)
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.netloc
                or parsed.hostname is None
                or parsed.path not in {"", "/"}
                or parsed.query
                or parsed.fragment
                or parsed.username
                or parsed.password
            ):
                raise ValueError("APP_PUBLIC_ORIGIN must be an origin without a path")
            if self.app_env == "production" and parsed.scheme != "https":
                raise ValueError("APP_PUBLIC_ORIGIN must use HTTPS in production")
        if (
            self.owner_password_hash is not None
            and not self.owner_password_hash.get_secret_value().startswith("$argon2id$")
        ):
            raise ValueError("OWNER_PASSWORD_HASH must be an Argon2id hash")
        if self.broker_order_submission_enabled:
            if self.execution_mode != "practice":
                raise ValueError("Broker order submission is allowed only in Practice mode")
            if not self.practice_order_submission_approved:
                raise ValueError("Practice order submission requires explicit owner approval")
            if not self.practice_account_is_dedicated:
                raise ValueError("Practice order submission requires a dedicated Practice account")
            if not self.practice_client_extensions_supported:
                raise ValueError("Practice account order correlation must be verified")
            if self.practice_account_hash_key is None:
                raise ValueError("Stable Practice account identity key is required")
            if self.database_url is None or not self.database_url.get_secret_value().startswith(
                ("postgres://", "postgresql://", "postgresql+psycopg://")
            ):
                raise ValueError("Practice order submission requires PostgreSQL")
            if not self.owner_auth_configured:
                raise ValueError("Owner authentication is required for Practice order submission")
            if not self.practice_credentials_configured:
                raise ValueError("Practice credentials are required for order submission")
        if self.app_env == "production":
            missing = [
                name
                for name, value in (
                    ("DATABASE_URL", self.database_url),
                    ("SESSION_SECRET", self.session_secret),
                    ("APP_PUBLIC_ORIGIN", self.app_public_origin),
                )
                if value is None
            ]
            if self.owner_password_hash is None and self.owner_setup_token is None:
                missing.append("OWNER_PASSWORD_HASH or OWNER_SETUP_TOKEN")
            if missing:
                raise ValueError("Required production settings are missing")
        return self

    @property
    def practice_credentials_configured(self) -> bool:
        return self.oanda_practice_token is not None and self.oanda_practice_account_id is not None

    @property
    def practice_identity_configured(self) -> bool:
        return (
            self.oanda_practice_account_id is not None
            and self.practice_account_hash_key is not None
        )

    @property
    def owner_auth_configured(self) -> bool:
        return (
            self.database_url is not None
            and self.session_secret is not None
            and (self.owner_password_hash is not None or self.owner_setup_token is not None)
        )

    @property
    def alert_delivery_configured(self) -> bool:
        """Return true only when delivery is explicitly enabled and fully configured."""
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

    def allowed_hosts(self) -> list[str]:
        """Return an explicit HTTP Host allowlist; never accept arbitrary hosts."""
        development_hosts = [
            "localhost",
            "127.0.0.1",
            "testserver",
            "*.replit.dev",
            "*.repl.co",
            "*.replit.app",
        ]
        if self.app_public_origin is None:
            return development_hosts
        hostname = urlsplit(self.app_public_origin).hostname
        assert hostname is not None
        if self.app_env == "production":
            return [hostname]
        return [hostname, *development_hosts]


def validate_practice_origin(value: str, *, stream: bool = False) -> str:
    """Validate an exact OANDA Practice HTTPS origin; live and injected hosts fail."""
    expected_origin = OANDA_PRACTICE_STREAM_ORIGIN if stream else OANDA_PRACTICE_REST_ORIGIN
    expected_host = urlsplit(expected_origin).hostname
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or parsed.hostname != expected_host
        or parsed.port not in {None, 443}
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path not in {"", "/"}
    ):
        raise ValueError("Broker origin is not an allowed OANDA Practice origin")
    return expected_origin
