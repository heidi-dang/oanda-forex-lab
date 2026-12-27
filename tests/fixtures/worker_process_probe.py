"""Test-only simulation worker process for advisory-lock crash coverage."""

from __future__ import annotations

import os
from threading import Event

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

import backend.workers.runner as worker_runner
from backend.core.config import Settings
from backend.workers.lock import WorkerAlreadyRunning


def _run() -> int:
    database_url = os.environ["TEST_POSTGRES_URL"]
    schema = os.environ["WORKER_TEST_SCHEMA"]
    lock_key = int(os.environ["WORKER_TEST_LOCK_KEY"])
    engine = create_engine(
        database_url,
        connect_args={"options": f"-csearch_path={schema}"},
        pool_pre_ping=True,
    )
    shutdown = Event()

    def synthetic_research_worker(
        *, sessions: sessionmaker[Session], worker: str, shutdown: Event
    ) -> None:
        del worker
        try:
            with sessions() as session:
                result = session.execute(
                    text(
                        "UPDATE worker_recovery_jobs "
                        "SET state='completed', execution_count=execution_count + 1 "
                        "WHERE id='synthetic-job' AND state='queued'"
                    )
                )
                session.commit()
            print("WORKER_LOCKED", flush=True)
            print(f"JOB_EXECUTIONS={result.rowcount}", flush=True)
        except Exception as error:
            print(f"WORKER_ERROR:{type(error).__name__}", flush=True)
            shutdown.set()
            return
        shutdown.wait()

    def synthetic_paper_worker(*, sessions: sessionmaker[Session], shutdown: Event) -> None:
        del sessions
        shutdown.wait()

    worker_runner.run_worker = synthetic_research_worker
    worker_runner.run_paper_worker = synthetic_paper_worker
    try:
        worker_runner.run_simulation_worker(
            Settings(_env_file=None, app_env="production"),
            engine,
            shutdown,
            poll_interval=0.02,
            lock_key=lock_key,
        )
    except WorkerAlreadyRunning:
        print("WORKER_ALREADY_RUNNING", flush=True)
        return 0
    except Exception as error:
        print(f"WORKER_ERROR:{type(error).__name__}", flush=True)
        return 2
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(_run())
