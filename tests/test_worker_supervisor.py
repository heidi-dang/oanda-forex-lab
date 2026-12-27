from __future__ import annotations

import os
import select
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from threading import Barrier, Event, Thread
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from backend.core.config import Settings
from backend.core.status import get_readiness_status, get_system_status
from backend.main import create_app
from backend.storage.models import Base
from backend.worker_main import main as worker_main
from backend.workers.config import load_worker_configuration
from backend.workers.health import simulation_worker_status
from backend.workers.lock import (
    WorkerAlreadyRunning,
    WorkerLease,
    WorkerLockError,
    simulation_worker_is_active,
)
from backend.workers.runner import (
    WorkerStartupError,
    WorkerStoppedUnexpectedly,
    run_simulation_worker,
    validate_worker_settings,
)


@pytest.fixture()
def worker_engine() -> Iterator[Engine]:
    database_url = os.getenv("TEST_POSTGRES_URL")
    if not database_url:
        pytest.skip("TEST_POSTGRES_URL is only configured in PostgreSQL CI")
    schema = f"worker_{uuid4().hex}"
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
        yield engine
    finally:
        engine.dispose()
        with admin_engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin_engine.dispose()


def _lock_key() -> int:
    return int.from_bytes(uuid4().bytes[:8], "big") & ((1 << 63) - 1)


def test_worker_rejects_practice_mode() -> None:
    settings = Settings(_env_file=None, execution_mode="practice")

    with pytest.raises(WorkerStartupError, match="paused simulation mode"):
        validate_worker_settings(settings)


def test_worker_configuration_uses_only_minimal_environment() -> None:
    configuration = load_worker_configuration(
        {
            "DATABASE_URL": "postgresql://localhost/worker_test",
            "OANDA_PRACTICE_TOKEN": "synthetic-unused-token",
            "OWNER_PASSWORD_HASH": "synthetic-unused-owner-hash",
            "SESSION_SECRET": "synthetic-unused-session-secret",
        }
    )

    assert configuration.execution_mode == "simulation"
    assert configuration.trading_startup_state == "paused"
    assert configuration.broker_order_submission_enabled is False
    assert not hasattr(configuration, "oanda_practice_token")
    assert not hasattr(configuration, "owner_password_hash")


def test_worker_configuration_rejects_practice_and_submission() -> None:
    practice = load_worker_configuration(
        {
            "DATABASE_URL": "postgresql://localhost/worker_test",
            "EXECUTION_MODE": "practice",
        }
    )
    submissions = load_worker_configuration(
        {
            "DATABASE_URL": "postgresql://localhost/worker_test",
            "BROKER_ORDER_SUBMISSION_ENABLED": "true",
        }
    )

    with pytest.raises(WorkerStartupError, match="paused simulation mode"):
        validate_worker_settings(practice)
    with pytest.raises(WorkerStartupError, match="paused simulation mode"):
        validate_worker_settings(submissions)


def test_worker_status_is_unavailable_if_api_startup_is_not_paused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import backend.workers.health as health

    settings = SimpleNamespace(
        app_env="production",
        execution_mode="simulation",
        trading_startup_state="armed",
        broker_order_submission_enabled=False,
    )
    monkeypatch.setattr(health, "simulation_worker_is_active", lambda _engine: True)

    assert simulation_worker_status(settings, engine=None) == (False, False)


def test_worker_lock_checks_fail_closed_when_database_connect_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = create_engine("sqlite://")
    monkeypatch.setattr(engine.dialect, "name", "postgresql")

    def fail_connect() -> None:
        raise SQLAlchemyError("synthetic database outage")

    monkeypatch.setattr(engine, "connect", fail_connect)
    assert not simulation_worker_is_active(engine)
    with pytest.raises(WorkerLockError, match="Could not acquire"):
        WorkerLease.try_acquire(engine)
    engine.dispose()


def test_worker_cli_needs_only_database_and_safe_mode_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import backend.worker_main as cli

    class FakeEngine:
        disposed = False

        def dispose(self) -> None:
            self.disposed = True

    engine = FakeEngine()
    monkeypatch.setenv("DATABASE_URL", "postgresql://localhost/worker_test")
    monkeypatch.delenv("OWNER_PASSWORD_HASH", raising=False)
    monkeypatch.delenv("SESSION_SECRET", raising=False)
    monkeypatch.delenv("OANDA_PRACTICE_TOKEN", raising=False)
    monkeypatch.delenv("OANDA_PRACTICE_ACCOUNT_ID", raising=False)
    monkeypatch.setattr(cli, "create_database_engine_from_url", lambda _url: engine)
    monkeypatch.setattr(cli.signal, "signal", lambda *_args: None)
    monkeypatch.setattr(cli, "run_simulation_worker", lambda *_args: None)

    assert worker_main() == 0
    assert engine.disposed


def test_worker_cli_does_not_log_unexpected_startup_details(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    import backend.worker_main as cli

    monkeypatch.setenv("DATABASE_URL", "postgresql://localhost/worker_test")

    def fail_engine(_url: object) -> None:
        raise RuntimeError("synthetic-secret-value")

    monkeypatch.setattr(cli, "create_database_engine_from_url", fail_engine)

    assert worker_main() == 2
    assert "synthetic-secret-value" not in caplog.text


def test_production_api_reports_missing_simulation_workers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import backend.main as main

    worker_started = Event()

    def unexpected_worker(*_args: object, **_kwargs: object) -> None:
        worker_started.set()

    monkeypatch.setattr(main, "run_simulation_worker", unexpected_worker)
    settings = Settings(
        _env_file=None,
        app_env="production",
        app_public_origin="https://lab.example",
        database_url="sqlite:///synthetic-worker-readiness.db",
        session_secret="s" * 32,
        owner_password_hash="$argon2id$synthetic-only",
    )
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)

    try:
        with TestClient(
            create_app(settings, database_engine=engine),
            base_url="https://lab.example",
        ) as client:
            response = client.get("/api/v1/health/ready")
            status = client.get("/api/v1/system/status")
    finally:
        engine.dispose()

    assert response.status_code == 503
    assert "research_worker_unavailable" in response.json()["reasons"]
    assert "paper_worker_unavailable" in response.json()["reasons"]
    assert response.json()["researchWorkerReady"] is False
    assert response.json()["paperWorkerReady"] is False
    assert status.json()["researchWorkerReady"] is False
    assert status.json()["paperWorkerReady"] is False
    assert status.json()["brokerOrderSubmissionEnabled"] is False
    assert not worker_started.is_set()


def test_development_api_starts_and_stops_simulation_supervisor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import backend.main as main

    started = Event()
    stopped = Event()

    def supervised_worker(_settings: object, _engine: object, shutdown: Event) -> None:
        started.set()
        if shutdown.wait(timeout=2):
            stopped.set()

    monkeypatch.setattr(main, "run_simulation_worker", supervised_worker)
    settings = Settings(_env_file=None, app_env="development", database_url="sqlite://")
    engine = create_engine("sqlite://")

    try:
        with TestClient(create_app(settings, database_engine=engine)) as client:
            assert client.get("/api/healthz").status_code == 200
            assert started.wait(timeout=2)
    finally:
        engine.dispose()

    assert stopped.wait(timeout=2)


@pytest.mark.postgres
def test_worker_lock_prevents_duplicates_and_recovers_after_connection_loss(
    worker_engine: Engine,
) -> None:
    key = _lock_key()
    first = WorkerLease.try_acquire(worker_engine, lock_key=key)
    assert first is not None
    assert simulation_worker_is_active(worker_engine, lock_key=key)
    assert WorkerLease.try_acquire(worker_engine, lock_key=key) is None

    first._connection.invalidate()
    assert not first.is_healthy()
    assert not first.release()
    assert not simulation_worker_is_active(worker_engine, lock_key=key)

    recovered = WorkerLease.try_acquire(worker_engine, lock_key=key)
    assert recovered is not None
    assert recovered.release()


@pytest.mark.postgres
def test_api_status_tracks_the_process_shared_worker_lock(worker_engine: Engine) -> None:
    settings = Settings(
        _env_file=None,
        app_env="production",
        app_public_origin="https://lab.example",
        database_url="postgresql://localhost/worker_test",
        session_secret="s" * 32,
        owner_password_hash="$argon2id$synthetic-only",
    )

    lease = WorkerLease.try_acquire(worker_engine)
    assert lease is not None
    ready = get_readiness_status(settings, worker_engine)
    system = get_system_status(settings, worker_engine)
    assert ready.research_worker_ready is True
    assert ready.paper_worker_ready is True
    assert "research_worker_unavailable" not in ready.reasons
    assert "paper_worker_unavailable" not in ready.reasons
    assert system.research_worker_ready is True
    assert system.paper_worker_ready is True

    assert lease.release()
    unavailable = get_readiness_status(settings, worker_engine)
    assert unavailable.research_worker_ready is False
    assert unavailable.paper_worker_ready is False
    assert "research_worker_unavailable" in unavailable.reasons
    assert "paper_worker_unavailable" in unavailable.reasons


@pytest.mark.postgres
def test_worker_process_stops_both_children_and_releases_lock(
    worker_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import backend.workers.runner as runner

    key = _lock_key()
    started = Barrier(3)
    shutdown = Event()
    failures: list[BaseException] = []

    def research_worker(*, sessions: object, worker: str, shutdown: Event) -> None:
        del sessions, worker
        started.wait(timeout=5)
        shutdown.wait()

    def paper_worker(*, sessions: object, shutdown: Event) -> None:
        del sessions
        started.wait(timeout=5)
        shutdown.wait()

    monkeypatch.setattr(runner, "run_worker", research_worker)
    monkeypatch.setattr(runner, "run_paper_worker", paper_worker)

    def run() -> None:
        try:
            run_simulation_worker(
                Settings(_env_file=None),
                worker_engine,
                shutdown,
                poll_interval=0.02,
                lock_key=key,
            )
        except BaseException as error:
            failures.append(error)

    supervisor = Thread(target=run)
    supervisor.start()
    started.wait(timeout=5)
    assert simulation_worker_is_active(worker_engine, lock_key=key)
    with pytest.raises(WorkerAlreadyRunning):
        run_simulation_worker(
            Settings(_env_file=None),
            worker_engine,
            Event(),
            poll_interval=0.02,
            lock_key=key,
        )

    shutdown.set()
    supervisor.join(timeout=5)

    assert not supervisor.is_alive()
    assert failures == []
    assert not simulation_worker_is_active(worker_engine, lock_key=key)


@pytest.mark.postgres
def test_worker_thread_loss_stops_sibling_and_releases_lock(
    worker_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import backend.workers.runner as runner

    key = _lock_key()
    paper_started = Event()
    failures: list[BaseException] = []

    def failed_research_worker(*, sessions: object, worker: str, shutdown: Event) -> None:
        del sessions, worker, shutdown

    def waiting_paper_worker(*, sessions: object, shutdown: Event) -> None:
        del sessions
        paper_started.set()
        shutdown.wait()

    monkeypatch.setattr(runner, "run_worker", failed_research_worker)
    monkeypatch.setattr(runner, "run_paper_worker", waiting_paper_worker)

    def run() -> None:
        try:
            run_simulation_worker(
                Settings(_env_file=None),
                worker_engine,
                Event(),
                poll_interval=0.02,
                lock_key=key,
            )
        except BaseException as error:
            failures.append(error)

    supervisor = Thread(target=run)
    supervisor.start()
    assert paper_started.wait(timeout=5)
    supervisor.join(timeout=5)

    assert not supervisor.is_alive()
    assert len(failures) == 1
    assert isinstance(failures[0], WorkerStoppedUnexpectedly)
    assert not simulation_worker_is_active(worker_engine, lock_key=key)


def _start_worker_process(*, schema: str, lock_key: int) -> subprocess.Popen[str]:
    project_root = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    environment["WORKER_TEST_SCHEMA"] = schema
    environment["WORKER_TEST_LOCK_KEY"] = str(lock_key)
    environment["PYTHONPATH"] = str(project_root)
    environment["EXECUTION_MODE"] = "simulation"
    environment["TRADING_STARTUP_STATE"] = "paused"
    environment["BROKER_ORDER_SUBMISSION_ENABLED"] = "false"
    for name in (
        "OANDA_PRACTICE_TOKEN",
        "OANDA_PRACTICE_ACCOUNT_ID",
        "PRACTICE_ORDER_SUBMISSION_APPROVED",
        "PRACTICE_ACCOUNT_IS_DEDICATED",
        "PRACTICE_CLIENT_EXTENSIONS_SUPPORTED",
        "OWNER_PASSWORD_HASH",
        "SESSION_SECRET",
        "RESEND_API_KEY",
        "ALERTS_FROM_EMAIL",
        "ALERTS_TO_EMAIL",
    ):
        environment.pop(name, None)
    return subprocess.Popen(
        [sys.executable, str(project_root / "tests/fixtures/worker_process_probe.py")],
        cwd=project_root,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )


def _read_worker_line(process: subprocess.Popen[str], *, timeout: float = 15) -> str:
    assert process.stdout is not None
    ready, _, _ = select.select([process.stdout], [], [], timeout)
    if not ready:
        raise AssertionError(f"Worker process did not report status; exit code={process.poll()}")
    line = process.stdout.readline()
    if not line:
        raise AssertionError(
            f"Worker process exited before reporting status; exit code={process.poll()}"
        )
    return line.strip()


def _kill_worker_process(process: subprocess.Popen[str] | None) -> None:
    if process is None or process.poll() is not None:
        return
    process.kill()
    process.wait(timeout=10)


@pytest.mark.postgres
def test_abrupt_worker_process_exit_releases_lock_without_replaying_job(
    worker_engine: Engine,
) -> None:
    with worker_engine.connect() as connection:
        schema = str(connection.execute(text("SELECT current_schema()")).scalar_one())
    assert schema.startswith("worker_") and schema.removeprefix("worker_").isalnum()
    key = _lock_key()
    first: subprocess.Popen[str] | None = None
    second: subprocess.Popen[str] | None = None
    replacement: subprocess.Popen[str] | None = None

    with worker_engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE worker_recovery_jobs ("
                "id TEXT PRIMARY KEY, state TEXT NOT NULL, execution_count INTEGER NOT NULL)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO worker_recovery_jobs (id, state, execution_count) "
                "VALUES ('synthetic-job', 'queued', 0)"
            )
        )

    try:
        first = _start_worker_process(schema=schema, lock_key=key)
        assert _read_worker_line(first) == "WORKER_LOCKED"
        assert _read_worker_line(first) == "JOB_EXECUTIONS=1"
        assert first.poll() is None

        second = _start_worker_process(schema=schema, lock_key=key)
        assert _read_worker_line(second) == "WORKER_ALREADY_RUNNING"
        assert second.wait(timeout=10) == 0
        with worker_engine.connect() as connection:
            executions = connection.execute(
                text("SELECT execution_count FROM worker_recovery_jobs WHERE id='synthetic-job'")
            ).scalar_one()
        assert executions == 1

        first.kill()
        first.wait(timeout=10)
        deadline = time.monotonic() + 10
        while simulation_worker_is_active(worker_engine, lock_key=key):
            if time.monotonic() >= deadline:
                raise AssertionError("PostgreSQL did not release the lock after worker termination")
            time.sleep(0.05)

        replacement = _start_worker_process(schema=schema, lock_key=key)
        assert _read_worker_line(replacement) == "WORKER_LOCKED"
        assert _read_worker_line(replacement) == "JOB_EXECUTIONS=0"
        assert simulation_worker_is_active(worker_engine, lock_key=key)
        with worker_engine.connect() as connection:
            executions = connection.execute(
                text("SELECT execution_count FROM worker_recovery_jobs WHERE id='synthetic-job'")
            ).scalar_one()
        assert executions == 1
    finally:
        for process in (second, replacement, first):
            _kill_worker_process(process)
        with worker_engine.begin() as connection:
            connection.execute(text("DROP TABLE IF EXISTS worker_recovery_jobs"))
