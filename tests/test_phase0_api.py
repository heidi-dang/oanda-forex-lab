from __future__ import annotations

from pathlib import Path

from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from backend.core.config import Settings
from backend.main import create_app
from backend.storage.models import Base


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
    assert response.json() == {"detail": "Service is not configured"}


def test_unknown_host_is_rejected() -> None:
    client = TestClient(create_app(Settings(_env_file=None)))
    response = client.get("/api/v1/system/status", headers={"host": "attacker.example"})

    assert response.status_code == 400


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
            headers={"Origin": "https://lab.example"},
            json={"password": "wrong"},
        )
        assert failure.status_code == 401
        assert failure.json() == {"detail": "Invalid credentials"}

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


def test_origin_validation_rejects_scheme_mismatch_without_public_origin_setting() -> None:
    client = TestClient(create_app(Settings(_env_file=None)), base_url="https://localhost")

    response = client.post(
        "/api/v1/auth/login",
        headers={"Origin": "http://localhost"},
        json={"password": "not-a-real-password"},
    )

    assert response.status_code == 403
