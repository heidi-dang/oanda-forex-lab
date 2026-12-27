"""Test-only simulation worker process for advisory-lock crash coverage."""

from __future__ import annotations

import os
import time

from sqlalchemy import create_engine, text

from backend.workers.lock import WorkerLease


def _run() -> int:
    database_url = os.environ["TEST_POSTGRES_URL"]
    schema = os.environ["WORKER_TEST_SCHEMA"]
    lock_key = int(os.environ["WORKER_TEST_LOCK_KEY"])
    engine = create_engine(
        database_url,
        connect_args={"connect_timeout": 5, "options": f"-csearch_path={schema}"},
        pool_pre_ping=True,
    )
    lease: WorkerLease | None = None
    try:
        lease = WorkerLease.try_acquire(engine, lock_key=lock_key)
        if lease is None:
            print("WORKER_ALREADY_RUNNING", flush=True)
            return 0
        print("WORKER_LOCKED", flush=True)
        with engine.begin() as connection:
            result = connection.execute(
                text(
                    "UPDATE worker_recovery_jobs "
                    "SET state='completed', execution_count=execution_count + 1 "
                    "WHERE id='synthetic-job' AND state='queued'"
                )
            )
        print(f"JOB_EXECUTIONS={result.rowcount}", flush=True)
        while lease.is_healthy():
            time.sleep(0.1)
        return 2
    except Exception as error:
        print(f"WORKER_ERROR:{type(error).__name__}", flush=True)
        return 2
    finally:
        if lease is not None:
            lease.release()
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(_run())
