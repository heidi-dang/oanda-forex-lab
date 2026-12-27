from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from backend.core.config import (
    OANDA_PRACTICE_REST_ORIGIN,
    OANDA_PRACTICE_STREAM_ORIGIN,
    Settings,
    validate_practice_origin,
)
from backend.core.identity import practice_control_id, stable_account_hash
from backend.core.status import get_readiness_status, get_system_status
from backend.storage.models import Base, PracticeRuntimeControl


def test_defaults_are_paused_simulation_without_order_submission() -> None:
    settings = Settings(_env_file=None)

    assert settings.execution_mode == "simulation"
    assert settings.trading_startup_state == "paused"
    assert settings.broker_order_submission_enabled is False
    assert settings.alerts_enabled is False
    assert settings.alert_delivery_configured is False
    assert settings.owner_password_hash is None
    status = get_system_status(settings)
    assert status.state == "paused"
    assert status.broker_order_submission_enabled is False
    assert status.broker_adapter_implemented is True


@pytest.mark.parametrize("mode", ["live", "real", "production-trading", "LIVE"])
def test_rejects_live_or_unknown_execution_mode(mode: str) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, execution_mode=mode)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "override",
    [
        {"trading_startup_state": "armed"},
        {"trading_startup_state": "running"},
        {"broker_order_submission_enabled": True},
    ],
)
def test_rejects_unsafe_startup_or_mutation_override(override: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **override)  # type: ignore[arg-type]


def test_missing_practice_credentials_remain_offline_and_safe() -> None:
    settings = Settings(_env_file=None, execution_mode="practice")

    assert settings.practice_credentials_configured is False
    assert get_system_status(settings).broker_order_submission_enabled is False
    assert get_system_status(settings).state == "unavailable"
    assert get_readiness_status(settings).state == "unavailable"


def test_practice_status_uses_persisted_control_and_freshness() -> None:
    settings = Settings(
        _env_file=None,
        app_env="test",
        execution_mode="practice",
        broker_order_submission_enabled=True,
        practice_order_submission_approved=True,
        practice_account_is_dedicated=True,
        practice_client_extensions_supported=True,
        oanda_practice_token="synthetic-test-token",
        oanda_practice_account_id="111-222-3333333-444",
        practice_account_hash_key="k" * 32,
        database_url="postgresql://synthetic:synthetic@localhost/synthetic",
        session_secret="s" * 32,
        owner_password_hash="$argon2id$synthetic-placeholder",
    )
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(
            text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)")
        )
        connection.execute(text("INSERT INTO alembic_version VALUES ('0008_account_scoped_audit')"))
    now = datetime.now(UTC)
    account_hash = stable_account_hash(
        "111-222-3333333-444",
        "k" * 32,
    )
    control_id = practice_control_id(account_hash)
    with Session(engine) as session:
        session.add(
            PracticeRuntimeControl(
                id=control_id,
                execution_mode="practice",
                account_hash=account_hash,
                state="armed",
                generation=4,
                reconciliation_healthy=True,
                last_reconciled_at=now - timedelta(seconds=30),
                updated_at=now,
            )
        )
        session.commit()

    stale_status = get_system_status(settings, engine)
    stale_readiness = get_readiness_status(settings, engine)
    assert stale_status.state == "fault"
    assert stale_readiness.ready is False
    assert stale_readiness.state == "fault"
    assert "practice_engine_fault" in stale_readiness.reasons

    with Session(engine) as session:
        control = session.get(PracticeRuntimeControl, control_id)
        assert control is not None
        control.last_reconciled_at = datetime.now(UTC) - timedelta(seconds=1)
        session.commit()
    assert get_system_status(settings, engine).state == "armed"
    assert get_readiness_status(settings, engine).ready is True

    with Session(engine) as session:
        control = session.get(PracticeRuntimeControl, control_id)
        assert control is not None
        control.state = "fault"
        control.latch_reason = "test_fault"
        session.commit()
    assert get_system_status(settings, engine).state == "fault"
    assert get_readiness_status(settings, engine).ready is False
    engine.dispose()


def test_practice_submission_needs_separate_owner_and_account_approval() -> None:
    approved_settings = {
        "execution_mode": "practice",
        "broker_order_submission_enabled": True,
        "practice_order_submission_approved": True,
        "practice_account_is_dedicated": True,
        "practice_client_extensions_supported": True,
        "oanda_practice_token": "synthetic-test-token",
        "oanda_practice_account_id": "111-222-3333333-444",
        "practice_account_hash_key": "k" * 32,
        "database_url": "postgresql://synthetic:synthetic@localhost/synthetic",
        "session_secret": "s" * 32,
        "owner_password_hash": "$argon2id$synthetic-placeholder",
    }
    settings = Settings(_env_file=None, app_env="test", **approved_settings)  # type: ignore[arg-type]
    assert settings.broker_order_submission_enabled is True
    assert settings.execution_mode == "practice"

    for gate in (
        "practice_order_submission_approved",
        "practice_account_is_dedicated",
        "practice_client_extensions_supported",
    ):
        with pytest.raises(ValidationError):
            Settings(
                _env_file=None,
                app_env="test",
                **{**approved_settings, gate: False},
            )  # type: ignore[arg-type]

    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            app_env="test",
            **{**approved_settings, "owner_password_hash": None},
        )  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "origin",
    [
        "http://api-fxpractice.oanda.com",
        "https://api-fxtrade.oanda.com",
        "https://api-fxpractice.oanda.com.evil.test",
        "https://user@api-fxpractice.oanda.com",
        "https://api-fxpractice.oanda.com:444",
        "https://api-fxpractice.oanda.com/path",
        "https://api-fxpractice.oanda.com?next=https://api-fxtrade.oanda.com",
        "//api-fxpractice.oanda.com",
    ],
)
def test_practice_origin_rejects_live_and_injected_destinations(origin: str) -> None:
    with pytest.raises(ValueError):
        validate_practice_origin(origin)


@pytest.mark.parametrize(
    ("origin", "stream"),
    [
        ("https://api-fxpractice.oanda.com", False),
        ("https://stream-fxpractice.oanda.com", True),
    ],
)
def test_exact_https_practice_origins_are_the_only_allowed_origins(
    origin: str, stream: bool
) -> None:
    assert validate_practice_origin(origin, stream=stream) == origin


def test_practice_origins_are_hardcoded_and_not_caller_selectable() -> None:
    assert OANDA_PRACTICE_REST_ORIGIN == "https://api-fxpractice.oanda.com"
    assert OANDA_PRACTICE_STREAM_ORIGIN == "https://stream-fxpractice.oanda.com"
    with pytest.raises(ValueError):
        validate_practice_origin("https://api-fxtrade.oanda.com")


def test_secret_fields_are_redacted_from_repr_and_serialized_values() -> None:
    sentinel = "do-not-render-this-practice-token"
    settings = Settings(_env_file=None, oanda_practice_token=sentinel)
    assert sentinel not in repr(settings)
    assert sentinel not in str(settings.model_dump())


def test_production_requires_auth_database_and_https_origin() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, app_env="production")
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            app_env="production",
            app_public_origin="http://lab.example",
            database_url="postgresql://unused",
            session_secret="s" * 32,
            owner_password_hash="unused",
        )


@pytest.mark.parametrize(
    "origin",
    [
        "https://lab.example/app",
        "https://user@lab.example",
        "https://lab.example?next=elsewhere",
        "https://lab.example#section",
        "https://:",
    ],
)
def test_public_origin_rejects_paths_credentials_queries_fragments_and_empty_host(
    origin: str,
) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, app_public_origin=origin)


def test_production_accepts_complete_https_configuration_and_locks_host() -> None:
    settings = Settings(
        _env_file=None,
        app_env="production",
        app_public_origin="https://lab.example",
        database_url="postgresql://unused",
        session_secret="s" * 32,
        owner_password_hash="$argon2id$test-placeholder",
    )

    assert settings.allowed_hosts() == ["lab.example"]


def test_development_public_origin_is_added_to_explicit_host_allowlist() -> None:
    settings = Settings(_env_file=None, app_public_origin="https://lab.example")

    assert settings.allowed_hosts()[0] == "lab.example"
    assert "localhost" in settings.allowed_hosts()


def test_session_secret_requires_at_least_32_characters() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, session_secret="s" * 31)


def test_rejects_non_argon2id_owner_password_hash() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, owner_password_hash="not-an-argon2id-hash")
