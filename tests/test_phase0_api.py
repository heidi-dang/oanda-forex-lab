from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from argon2 import PasswordHasher
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.api.auth import SESSION_COOKIE, SESSION_TTL, _secret, _verify_owner_password
from backend.core.config import Settings
from backend.main import create_app
from backend.storage.models import AuthSession, Base, OwnerCredential


def test_malformed_unicode_password_is_rejected_without_raising() -> None:
    settings = Settings(
        _env_file=None,
        owner_password_hash=PasswordHasher().hash("synthetic-password"),
    )

    assert _verify_owner_password("\ud800", settings.owner_password_hash) is False


def test_non_utf8_session_secret_fails_closed() -> None:
    settings = Settings(_env_file=None, session_secret="\ud800" * 32)

    with pytest.raises(HTTPException) as error:
        _secret(settings)

    assert error.value.status_code == 503


def test_public_status_reports_only_paused_phase0_capabilities() -> None:
    client = TestClient(create_app(Settings(_env_file=None)))

    health = client.get("/api/healthz")
    status = client.get("/api/v1/system/status")
    readiness = client.get("/api/v1/health/ready")

    assert health.status_code == 200
    assert health.json() == {"status": "ok"}
    assert status.status_code == 200
    assert status.json()["mode"] == "simulation"
    assert status.json()["state"] == "paused"
    assert status.json()["brokerOrderSubmissionEnabled"] is False
    assert status.json()["brokerAdapterImplemented"] is True
    assert status.json()["alertsConfigured"] is False
    assert status.json()["alertDeliveryState"] == "disabled"
    assert status.json()["alertMonitorState"] == "unavailable"
    assert "oandaPracticeToken" not in status.text
    assert readiness.status_code == 503
    assert readiness.json()["ready"] is False
    assert "database_not_configured" in readiness.json()["reasons"]
    assert readiness.json()["brokerOrderSubmissionEnabled"] is False


def test_owner_session_is_not_authenticated_without_a_cookie() -> None:
    settings = Settings(_env_file=None)
    client = TestClient(create_app(settings))

    response = client.get("/api/v1/auth/me")

    assert response.status_code == 200
    assert response.json() == {"authenticated": False, "csrfToken": None}
    assert client.get("/api/v1/auth/setup/status").json() == {"setupAvailable": False}


def test_auth_mutations_fail_closed_without_database_configuration() -> None:
    settings = Settings(
        _env_file=None,
        app_public_origin="https://lab.example",
        session_secret="s" * 32,
        owner_password_hash=PasswordHasher().hash("test-only-password"),
    )
    client = TestClient(create_app(settings))

    response = client.post(
        "/api/v1/auth/login",
        headers={"Origin": "https://lab.example"},
        json={"password": "not-a-real-password"},
    )

    assert response.status_code == 503
    assert response.json()["code"] == "service_unavailable"
    assert response.json()["requestId"] == response.headers["x-request-id"]


def test_unknown_host_is_rejected() -> None:
    client = TestClient(create_app(Settings(_env_file=None)))
    response = client.get("/api/v1/system/status", headers={"host": "attacker.example"})

    assert response.status_code == 400
    assert response.headers.get("x-request-id")


def test_practice_secrets_never_appear_in_status_response() -> None:
    token = "practice-token-never-render"
    account = "practice-account-never-render"
    settings = Settings(
        _env_file=None,
        oanda_practice_token=token,
        oanda_practice_account_id=account,
    )
    client = TestClient(create_app(settings))

    response = client.get("/api/v1/system/status")

    assert response.status_code == 200
    assert response.json()["practiceCredentialsConfigured"] is True
    assert token not in response.text
    assert account not in response.text


def test_owner_login_creates_revocable_http_only_session(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        app_env="test",
        app_public_origin="https://lab.example",
        session_secret="s" * 32,
        owner_password_hash=PasswordHasher().hash("test-only-password"),
        database_url="sqlite:///unused-by-injected-engine",
    )
    engine = create_engine(f"sqlite:///{tmp_path / 'sessions.db'}")
    Base.metadata.create_all(engine)
    client = TestClient(
        create_app(settings, database_engine=engine), base_url="https://lab.example"
    )

    login = client.post(
        "/api/v1/auth/login",
        headers={"Origin": "https://lab.example"},
        json={"password": "test-only-password"},
    )

    assert login.status_code == 200
    assert login.json()["authenticated"] is True
    assert login.json()["csrfToken"]
    assert "test-only-password" not in login.text
    cookie = login.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=strict" in cookie
    assert "secure" in cookie
    assert "max-age=1800" in cookie
    first_token = client.cookies.get(SESSION_COOKIE)
    assert first_token
    assert client.get("/api/v1/auth/me").json()["authenticated"] is True

    csrf_token = login.json()["csrfToken"]
    rejected = client.post(
        "/api/v1/auth/logout",
        headers={"Origin": "https://lab.example", "X-CSRF-Token": "incorrect"},
    )
    assert rejected.status_code == 403

    logout = client.post(
        "/api/v1/auth/logout",
        headers={"Origin": "https://lab.example", "X-CSRF-Token": csrf_token},
    )
    assert logout.status_code == 204
    replayed_logout = client.post(
        "/api/v1/auth/logout",
        headers={"Origin": "https://lab.example", "X-CSRF-Token": csrf_token},
    )
    assert replayed_logout.status_code == 401
    assert client.get("/api/v1/auth/me").json() == {
        "authenticated": False,
        "csrfToken": None,
    }
    revoked_session = client.get("/api/v1/auth/me", cookies={SESSION_COOKIE: first_token}).json()
    assert revoked_session["authenticated"] is False

    relogin = client.post(
        "/api/v1/auth/login",
        headers={"Origin": "https://lab.example"},
        json={"password": "test-only-password"},
    )
    assert relogin.status_code == 200
    assert client.cookies.get(SESSION_COOKIE) != first_token
    assert client.get("/api/v1/auth/me").json()["authenticated"] is True


def test_session_expiry_is_absolute_and_revocation_is_persisted(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        app_env="test",
        app_public_origin="https://lab.example",
        session_secret="s" * 32,
        owner_password_hash=PasswordHasher().hash("test-only-password"),
        database_url="sqlite:///unused-by-injected-engine",
    )
    engine = create_engine(f"sqlite:///{tmp_path / 'absolute-session.db'}")
    Base.metadata.create_all(engine)
    client = TestClient(
        create_app(settings, database_engine=engine), base_url="https://lab.example"
    )
    login = client.post(
        "/api/v1/auth/login",
        headers={"Origin": "https://lab.example"},
        json={"password": "test-only-password"},
    )
    assert login.status_code == 200
    token = client.cookies.get(SESSION_COOKIE)
    assert token

    with Session(engine) as db:
        record = db.scalar(
            select(AuthSession).where(
                AuthSession.token_hash == hashlib.sha256(token.encode()).hexdigest()
            )
        )
        assert record is not None
        assert record.expires_at - record.created_at == SESSION_TTL
        original_expiry = record.expires_at

    assert client.get("/api/v1/auth/me").json()["authenticated"] is True
    with Session(engine) as db:
        record = db.scalar(
            select(AuthSession).where(
                AuthSession.token_hash == hashlib.sha256(token.encode()).hexdigest()
            )
        )
        assert record is not None
        assert record.expires_at == original_expiry

    with Session(engine) as db:
        record = db.scalar(
            select(AuthSession).where(
                AuthSession.token_hash == hashlib.sha256(token.encode()).hexdigest()
            )
        )
        assert record is not None
        record.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()
    expired = client.get("/api/v1/auth/me")
    assert expired.status_code == 200
    assert expired.json()["authenticated"] is False


def test_logout_revocation_is_persisted(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        app_env="test",
        app_public_origin="https://lab.example",
        session_secret="s" * 32,
        owner_password_hash=PasswordHasher().hash("test-only-password"),
        database_url="sqlite:///unused-by-injected-engine",
    )
    engine = create_engine(f"sqlite:///{tmp_path / 'revoked-session.db'}")
    Base.metadata.create_all(engine)
    client = TestClient(
        create_app(settings, database_engine=engine), base_url="https://lab.example"
    )
    login = client.post(
        "/api/v1/auth/login",
        headers={"Origin": "https://lab.example"},
        json={"password": "test-only-password"},
    )
    token = client.cookies.get(SESSION_COOKIE)
    assert token
    logout = client.post(
        "/api/v1/auth/logout",
        headers={
            "Origin": "https://lab.example",
            "X-CSRF-Token": login.json()["csrfToken"],
        },
    )
    assert logout.status_code == 204
    with Session(engine) as db:
        record = db.scalar(
            select(AuthSession).where(
                AuthSession.token_hash == hashlib.sha256(token.encode()).hexdigest()
            )
        )
        assert record is not None and record.revoked_at is not None


def test_owner_login_rejects_bad_origin_and_throttles_repeated_failures(
    tmp_path: Path,
) -> None:
    settings = Settings(
        _env_file=None,
        app_env="test",
        app_public_origin="https://lab.example",
        session_secret="s" * 32,
        owner_password_hash=PasswordHasher().hash("test-only-password"),
        database_url="sqlite:///unused-by-injected-engine",
    )
    engine = create_engine(f"sqlite:///{tmp_path / 'throttle.db'}")
    Base.metadata.create_all(engine)
    client = TestClient(
        create_app(settings, database_engine=engine), base_url="https://lab.example"
    )

    rejected_origin = client.post(
        "/api/v1/auth/login",
        headers={"Origin": "https://attacker.example"},
        json={"password": "wrong"},
    )
    assert rejected_origin.status_code == 403

    for _ in range(5):
        failure = client.post(
            "/api/v1/auth/login",
            headers={
                "Origin": "https://lab.example",
                "X-Forwarded-For": f"198.51.100.{_ + 1}",
            },
            json={"password": "wrong"},
        )
        assert failure.status_code == 401
        assert failure.json()["code"] == "unauthorized"
        assert failure.json()["requestId"] == failure.headers["x-request-id"]

    throttled = client.post(
        "/api/v1/auth/login",
        headers={"Origin": "https://lab.example"},
        json={"password": "wrong"},
    )
    assert throttled.status_code == 429


def test_public_signup_does_not_exist() -> None:
    client = TestClient(create_app(Settings(_env_file=None)))
    response = client.get("/api/v1/auth/signup")
    assert response.status_code == 404


def test_one_time_owner_setup_saves_argon2id_hash_and_closes_setup(
    tmp_path: Path,
) -> None:
    setup_token = "synthetic-owner-setup-token-" + "x" * 32
    new_password = "new-owner-password-for-test-only"
    settings = Settings(
        _env_file=None,
        app_env="test",
        app_public_origin="https://lab.example",
        session_secret="s" * 32,
        owner_password_hash=PasswordHasher().hash("legacy-password-for-test"),
        owner_setup_token=setup_token,
        database_url="sqlite:///unused-by-injected-engine",
    )
    engine = create_engine(f"sqlite:///{tmp_path / 'one-time-owner-setup.db'}")
    Base.metadata.create_all(engine)
    client = TestClient(
        create_app(settings, database_engine=engine), base_url="https://lab.example"
    )

    assert client.get("/api/v1/auth/setup/status").json() == {"setupAvailable": True}
    legacy_login = client.post(
        "/api/v1/auth/login",
        headers={"Origin": "https://lab.example"},
        json={"password": "legacy-password-for-test"},
    )
    assert legacy_login.status_code == 200
    legacy_session = client.cookies.get(SESSION_COOKIE)
    assert legacy_session

    setup = client.post(
        "/api/v1/auth/setup",
        headers={"Origin": "https://lab.example"},
        json={"setupToken": setup_token, "password": new_password},
    )
    assert setup.status_code == 200
    assert setup.json()["authenticated"] is True
    assert setup_token not in setup.text
    assert new_password not in setup.text
    assert "owner_credentials" not in setup.text
    assert client.get("/api/v1/auth/setup/status").json() == {"setupAvailable": False}
    assert (
        client.get("/api/v1/auth/me", cookies={SESSION_COOKIE: legacy_session}).json()[
            "authenticated"
        ]
        is False
    )

    with Session(engine) as db:
        owner = db.get(OwnerCredential, "owner")
        assert owner is not None
        assert owner.password_hash.startswith("$argon2id$")
        assert owner.password_hash != new_password
        assert setup_token not in owner.password_hash
        original_password_hash = owner.password_hash

    client.cookies.clear()
    old_password_login = client.post(
        "/api/v1/auth/login",
        headers={"Origin": "https://lab.example"},
        json={"password": "legacy-password-for-test"},
    )
    assert old_password_login.status_code == 401

    new_password_login = client.post(
        "/api/v1/auth/login",
        headers={"Origin": "https://lab.example"},
        json={"password": new_password},
    )
    assert new_password_login.status_code == 200

    second_setup = client.post(
        "/api/v1/auth/setup",
        headers={"Origin": "https://lab.example"},
        json={"setupToken": setup_token, "password": "another-new-password-for-test"},
    )
    assert second_setup.status_code == 409
    with Session(engine) as db:
        owner_after_second_attempt = db.get(OwnerCredential, "owner")
        assert owner_after_second_attempt is not None
        assert owner_after_second_attempt.password_hash == original_password_hash


def test_one_time_owner_setup_rejects_wrong_token_and_short_password(
    tmp_path: Path,
) -> None:
    settings = Settings(
        _env_file=None,
        app_env="test",
        app_public_origin="https://lab.example",
        session_secret="s" * 32,
        owner_setup_token="configured-setup-token-" + "x" * 32,
        database_url="sqlite:///unused-by-injected-engine",
    )
    engine = create_engine(f"sqlite:///{tmp_path / 'owner-setup-rejections.db'}")
    Base.metadata.create_all(engine)
    client = TestClient(
        create_app(settings, database_engine=engine), base_url="https://lab.example"
    )
    headers = {"Origin": "https://lab.example"}

    invalid_token = client.post(
        "/api/v1/auth/setup",
        headers=headers,
        json={
            "setupToken": "wrong-setup-token-" + "y" * 32,
            "password": "valid-test-owner-password",
        },
    )
    assert invalid_token.status_code == 401
    assert "setupToken" not in invalid_token.text
    assert "valid-test-owner-password" not in invalid_token.text
    for _ in range(4):
        repeated_failure = client.post(
            "/api/v1/auth/setup",
            headers=headers,
            json={
                "setupToken": "wrong-setup-token-" + "y" * 32,
                "password": "valid-test-owner-password",
            },
        )
        assert repeated_failure.status_code == 401
    throttled_setup = client.post(
        "/api/v1/auth/setup",
        headers=headers,
        json={
            "setupToken": "wrong-setup-token-" + "y" * 32,
            "password": "valid-test-owner-password",
        },
    )
    assert throttled_setup.status_code == 429

    short_password = client.post(
        "/api/v1/auth/setup",
        headers=headers,
        json={
            "setupToken": settings.owner_setup_token.get_secret_value(),
            "password": "short",
        },
    )
    assert short_password.status_code == 422
    with Session(engine) as db:
        assert db.get(OwnerCredential, "owner") is None


def test_owner_setup_token_requires_at_least_32_characters() -> None:
    with pytest.raises(ValueError, match="OWNER_SETUP_TOKEN"):
        Settings(_env_file=None, owner_setup_token="too-short")


def test_origin_validation_rejects_scheme_mismatch_without_public_origin_setting() -> None:
    client = TestClient(create_app(Settings(_env_file=None)), base_url="https://localhost")

    response = client.post(
        "/api/v1/auth/login",
        headers={"Origin": "http://localhost"},
        json={"password": "not-a-real-password"},
    )

    assert response.status_code == 403
