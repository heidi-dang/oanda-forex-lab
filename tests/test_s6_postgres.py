from __future__ import annotations

import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from hashlib import sha256
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from backend.backtesting.jobs import JobLimit, claim, enqueue
from backend.storage.models import (
    Base,
    DatasetManifestRecord,
    ResearchExperimentRecord,
    ResearchJobRecord,
)


@pytest.fixture()
def s6_engine() -> Iterator[Engine]:
    database_url = os.getenv("TEST_POSTGRES_URL")
    if not database_url:
        pytest.skip("TEST_POSTGRES_URL is only configured in PostgreSQL CI")

    schema = f"s6_{uuid4().hex}"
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


def _seed_experiments(engine: Engine, owners: tuple[str, ...]) -> dict[str, str]:
    now = datetime.now(UTC)
    dataset_hash = sha256(uuid4().bytes).hexdigest()
    experiment_ids: dict[str, str] = {}
    with Session(engine) as db:
        db.add(
            DatasetManifestRecord(
                dataset_hash=dataset_hash,
                source="synthetic_ci",
                instrument="EUR_USD",
                granularity="M5",
                candle_count=1,
                start_time=now,
                end_time=now,
                price_components="BA",
                alignment_timezone="UTC",
                quality_status="validated",
                quality_flags_json="[]",
                calendar_version="test-calendar-v1",
                calendar_definition_json="{}",
                created_at=now,
            )
        )
        for owner in owners:
            experiment_id = str(uuid4())
            experiment_ids[owner] = experiment_id
            db.add(
                ResearchExperimentRecord(
                    id=experiment_id,
                    owner_key=owner,
                    state="development",
                    dataset_hash=dataset_hash,
                    strategy_id="TEST_STRATEGY",
                    strategy_version="1.0.0",
                    strategy_parameter_hash=sha256(f"params:{owner}".encode()).hexdigest(),
                    risk_policy_hash=sha256(f"policy:{owner}".encode()).hexdigest(),
                    costs_hash=sha256(f"costs:{owner}".encode()).hexdigest(),
                    code_revision=None,
                    implementation_hash=sha256(b"implementation").hexdigest(),
                    dependency_lock_hash=sha256(b"lock").hexdigest(),
                    configuration_hash=sha256(f"config:{owner}".encode()).hexdigest(),
                    configuration_json="{}",
                    trial_count=0,
                    version=1,
                    created_at=now,
                )
            )
        db.commit()
    return experiment_ids


@pytest.mark.postgres
def test_postgres_serializes_owner_job_limits_and_claims_distinct_jobs(
    s6_engine: Engine,
) -> None:
    owners = ("a" * 32, "b" * 32)
    experiment_ids = _seed_experiments(s6_engine, owners)
    enqueue_barrier = Barrier(2)

    def enqueue_for_owner(index: int) -> str:
        owner = owners[0]
        with Session(s6_engine) as db:
            enqueue_barrier.wait(timeout=10)
            try:
                row = enqueue(
                    db,
                    owner=owner,
                    experiment_id=experiment_ids[owner],
                    key=f"concurrent-owner-job-{index}",
                    request_hash=sha256(f"request:{index}".encode()).hexdigest(),
                )
                return row.id
            except JobLimit:
                db.rollback()
                return "limited"

    with ThreadPoolExecutor(max_workers=2) as pool:
        owner_results = list(pool.map(enqueue_for_owner, range(2)))
    assert owner_results.count("limited") == 1
    assert sum(result != "limited" for result in owner_results) == 1

    with Session(s6_engine) as db:
        other_owner_job = enqueue(
            db,
            owner=owners[1],
            experiment_id=experiment_ids[owners[1]],
            key="other-owner-job",
            request_hash=sha256(b"other-owner-request").hexdigest(),
        )
        other_owner_job_id = other_owner_job.id
        db.commit()

    claim_barrier = Barrier(2)

    def claim_for_worker(worker: str) -> tuple[str, str] | None:
        with Session(s6_engine) as db:
            claim_barrier.wait(timeout=10)
            row = claim(db, worker=worker)
            return None if row is None else (row.id, row.lease_owner or "")

    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(claim_for_worker, ("worker-a", "worker-b")))
    claimed = [claim for claim in claims if claim is not None]
    assert len(claimed) == 2
    assert len({claim[0] for claim in claimed}) == 2
    assert {claim[1] for claim in claimed} == {"worker-a", "worker-b"}
    assert other_owner_job_id in {claim[0] for claim in claimed}
    with Session(s6_engine) as db:
        states = db.scalars(
            select(ResearchJobRecord.state).where(
                ResearchJobRecord.id.in_([claim[0] for claim in claimed])
            )
        ).all()
    assert states == ["running", "running"]
