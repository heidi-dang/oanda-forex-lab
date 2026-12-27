from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor

import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from backend.api.auth import SESSION_COOKIE, LoginAttempt, _verify_owner_password
from backend.core.config import Settings
from backend.main import create_app
from backend.storage.models import Base, OwnerCredential
from tests.test_phase4_postgres import PostgresHarness


@pytest.fixture()
def s5_harness() -> Iterator[PostgresHarness]:
    database_url = os.getenv("TEST_POSTGRES_URL")
    if not database_url:
        pytest.skip("TEST_POSTGRES_URL is only configured in PostgreSQL CI")

    schema = f"s5_{uuid.uuid4().hex}"
    admin_engine = create_engine(database_url, pool_pre_ping=True)
    with admin_engine.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(
        database_url,
        connect_args={"options": f"-csearch_path={schema}"},
        pool_pre_ping=True,
    )
    Base.metadata.create_all(engine)
    try:
        yield PostgresHarness(database_url=database_url, schema=schema, engine=engine)
    finally:
        engine.dispose()
        with admin_engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin_engine.dispose()


@pytest.mark.postgres
def test_concurrent_login_throttle_ignores_forwarded_ip_headers(
    s5_harness: PostgresHarness,
) -> None:
    settings = Settings(
        _env_file=None,
        app_env="test",
        app_public_origin="https://lab.example",
        session_secret="s" * 32,
        owner_password_hash=PasswordHasher().hash("synthetic-correct-password"),
        database_url=s5_harness.database_url,
    )
    app = create_app(settings, database_engine=s5_harness.engine)

    def attempt(index: int) -> int:
        client = TestClient(app, base_url="https://lab.example")
        try:
            response = client.post(
                "/api/v1/auth/login",
                headers={
                    "Origin": "https://lab.example",
                    "X-Forwarded-For": f"198.51.100.{index + 1}",
                },
                json={"password": "synthetic-invalid-password"},
            )
            return response.status_code
        finally:
            client.close()

    with ThreadPoolExecutor(max_workers=8) as pool:
        statuses = list(pool.map(attempt, range(8)))

    assert statuses.count(401) == 5
    assert statuses.count(429) == 3
    with Session(s5_harness.engine) as session:
        attempts = session.scalars(select(LoginAttempt)).all()
    assert len(attempts) == 1
    assert attempts[0].attempt_count == 5


@pytest.mark.postgres
def test_concurrent_logout_and_relogin_keep_sessions_independent(
    s5_harness: PostgresHarness,
) -> None:
    settings = Settings(
        _env_file=None,
        app_env="test",
        app_public_origin="https://lab.example",
        session_secret="s" * 32,
        owner_password_hash=PasswordHasher().hash("synthetic-correct-password"),
        database_url=s5_harness.database_url,
    )
    app = create_app(settings, database_engine=s5_harness.engine)
    initial_client = TestClient(app, base_url="https://lab.example")
    initial_login = initial_client.post(
        "/api/v1/auth/login",
        headers={"Origin": "https://lab.example"},
        json={"password": "synthetic-correct-password"},
    )
    old_token = initial_client.cookies.get(SESSION_COOKIE)
    csrf_token = initial_login.json()["csrfToken"]
    assert initial_login.status_code == 200 and old_token

    def logout_old_session() -> int:
        client = TestClient(app, base_url="https://lab.example")
        try:
            response = client.post(
                "/api/v1/auth/logout",
                headers={
                    "Origin": "https://lab.example",
                    "X-CSRF-Token": csrf_token,
                },
                cookies={SESSION_COOKIE: old_token},
            )
            return response.status_code
        finally:
            client.close()

    def create_new_session() -> tuple[int, str | None]:
        client = TestClient(app, base_url="https://lab.example")
        try:
            response = client.post(
                "/api/v1/auth/login",
                headers={"Origin": "https://lab.example"},
                json={"password": "synthetic-correct-password"},
            )
            return response.status_code, client.cookies.get(SESSION_COOKIE)
        finally:
            client.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        logout_future = pool.submit(logout_old_session)
        login_future = pool.submit(create_new_session)
        logout_status = logout_future.result()
        login_status, new_token = login_future.result()

    assert logout_status == 204
    assert login_status == 200 and new_token and new_token != old_token
    verifier = TestClient(app, base_url="https://lab.example")
    old_session = verifier.get("/api/v1/auth/me", cookies={SESSION_COOKIE: old_token})
    new_session = verifier.get("/api/v1/auth/me", cookies={SESSION_COOKIE: new_token})
    assert old_session.json()["authenticated"] is False
    assert new_session.json()["authenticated"] is True


@pytest.mark.postgres
def test_concurrent_owner_setup_creates_only_one_database_credential(
    s5_harness: PostgresHarness,
) -> None:
    setup_token = "synthetic-owner-setup-token-" + "x" * 32
    candidate_passwords = (
        "synthetic-owner-password-candidate-one",
        "synthetic-owner-password-candidate-two",
    )
    settings = Settings(
        _env_file=None,
        app_env="test",
        app_public_origin="https://lab.example",
        session_secret="s" * 32,
        owner_setup_token=setup_token,
        database_url=s5_harness.database_url,
    )
    app = create_app(settings, database_engine=s5_harness.engine)

    def claim(password: str) -> int:
        client = TestClient(app, base_url="https://lab.example")
        try:
            response = client.post(
                "/api/v1/auth/setup",
                headers={"Origin": "https://lab.example"},
                json={"setupToken": setup_token, "password": password},
            )
            return response.status_code
        finally:
            client.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(claim, candidate_passwords))

    assert sorted(statuses) == [200, 409]
    with Session(s5_harness.engine) as session:
        credentials = session.scalars(select(OwnerCredential)).all()
    assert len(credentials) == 1
    stored_hash = SecretStr(credentials[0].password_hash)
    matching_passwords = [
        password
        for password in candidate_passwords
        if _verify_owner_password(password, stored_hash)
    ]
    assert len(matching_passwords) == 1
    assert all(password not in credentials[0].password_hash for password in candidate_passwords)
