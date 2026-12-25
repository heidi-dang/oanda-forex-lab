"""Exercise S5 PostgreSQL scope constraints and append-only evidence guards."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.core.config import Settings
from backend.storage.database import create_database_engine
from backend.storage.models import (
    DatasetManifestRecord,
    PaperLedgerEventRecord,
    PaperPortfolioRecord,
    ResearchExperimentRecord,
    ResearchJobRecord,
    ResearchReportRecord,
    RiskPolicyVersionRecord,
    StrategyVersionRecord,
)


def _required_engine() -> Engine:
    engine = create_database_engine(Settings())
    if engine is None:
        raise RuntimeError("DATABASE_URL is required for the PostgreSQL persistence drill")
    if engine.dialect.name != "postgresql":
        raise RuntimeError("The S5 scope and immutability drill requires PostgreSQL")
    return engine


def main() -> None:
    engine = _required_engine()
    now = datetime.now(UTC)
    suffix = uuid4().hex
    owner = f"owner-{suffix[:12]}"
    experiment_id = str(uuid4())
    job_id = str(uuid4())
    portfolio_id = str(uuid4())
    strategy_id = str(uuid4())
    policy_id = str(uuid4())
    dataset_hash = suffix + suffix
    strategy_hash = (suffix + "a" * 64)[:64]
    policy_hash = (suffix + "b" * 64)[:64]

    with Session(engine) as session:
        session.add(
            DatasetManifestRecord(
                dataset_hash=dataset_hash,
                source="synthetic_test",
                instrument="EUR_USD",
                granularity="M15",
                candle_count=0,
                start_time=None,
                end_time=None,
                price_components="M",
                alignment_timezone="UTC",
                quality_status="validated",
                quality_flags_json="[]",
                calendar_version="fixture-v1",
                calendar_definition_json="{}",
                created_at=now,
            )
        )
        session.add(
            StrategyVersionRecord(
                id=strategy_id,
                owner_key=owner,
                strategy_id="SYNTHETIC_MIGRATION_TEST",
                semantic_version="1.0.0",
                parameters_json="{}",
                content_hash=strategy_hash,
                approved=False,
                created_at=now,
            )
        )
        session.add(
            RiskPolicyVersionRecord(
                id=policy_id,
                owner_key=owner,
                policy_id="SYNTHETIC_MIGRATION_TEST",
                semantic_version="1.0.0",
                policy_json="{}",
                content_hash=policy_hash,
                approved=False,
                created_at=now,
            )
        )
        session.add(
            ResearchExperimentRecord(
                id=experiment_id,
                owner_key=owner,
                state="development",
                dataset_hash=dataset_hash,
                strategy_id="SYNTHETIC_MIGRATION_TEST",
                strategy_version="1.0.0",
                strategy_parameter_hash="c" * 64,
                risk_policy_hash=policy_hash,
                costs_hash="d" * 64,
                code_revision=None,
                implementation_hash="e" * 64,
                dependency_lock_hash="f" * 64,
                configuration_hash="1" * 64,
                configuration_json="{}",
                trial_count=0,
                version=1,
                created_at=now,
                frozen_at=None,
                holdout_released_at=None,
                retired_at=None,
            )
        )
        session.flush()
        session.add(
            ResearchJobRecord(
                id=job_id,
                owner_key=owner,
                execution_mode="simulation",
                account_hash=None,
                experiment_id=experiment_id,
                idempotency_key_hash="2" * 64,
                request_hash="3" * 64,
                state="succeeded",
                progress=100,
                stage="complete",
                attempt=1,
                lease_owner=None,
                lease_epoch=1,
                lease_expires_at=None,
                heartbeat_at=now,
                cancel_requested_at=None,
                error_code=None,
                created_at=now,
                updated_at=now,
                completed_at=now,
            )
        )
        session.flush()
        session.add(
            ResearchReportRecord(
                id=str(uuid4()),
                job_id=job_id,
                owner_key=owner,
                execution_mode="simulation",
                manifest_hash="4" * 64,
                artifact_hash="5" * 64,
                metrics_json="{}",
                holdout_state="sealed",
                created_at=now,
            )
        )
        session.add(
            PaperPortfolioRecord(
                id=portfolio_id,
                owner_key=owner,
                execution_mode="simulation",
                account_hash=None,
                portfolio_key=f"synthetic-{suffix[:12]}",
                currency="USD",
                initial_balance=Decimal("10000"),
                state="paused",
                generation=0,
                dataset_hash=dataset_hash,
                strategy_version_id=strategy_id,
                risk_policy_version_id=policy_id,
                last_event_seq=0,
                created_at=now,
                updated_at=now,
            )
        )
        session.commit()

    with Session(engine) as session:
        session.add(
            PaperLedgerEventRecord(
                id=str(uuid4()),
                portfolio_id=portfolio_id,
                owner_key=f"other-{suffix[:10]}",
                execution_mode="simulation",
                sequence=1,
                source_event_id="cross-scope-probe",
                event_type="fill",
                instrument="EUR_USD",
                signed_units=Decimal("1"),
                price=Decimal("1.1"),
                conversion_rate=Decimal("1"),
                fee=Decimal("0"),
                financing=Decimal("0"),
                external_flow=Decimal("0"),
                currency="USD",
                observed_at=now,
                intent_id=None,
                payload_hash="6" * 64,
            )
        )
        try:
            session.commit()
        except SQLAlchemyError:
            session.rollback()
        else:
            raise AssertionError("Cross-owner paper ledger reference was accepted")

    with Session(engine) as session:
        event = PaperLedgerEventRecord(
            id=str(uuid4()),
            portfolio_id=portfolio_id,
            owner_key=owner,
            execution_mode="simulation",
            sequence=1,
            source_event_id="valid-synthetic-probe",
            event_type="fill",
            instrument="EUR_USD",
            signed_units=Decimal("1"),
            price=Decimal("1.1"),
            conversion_rate=Decimal("1"),
            fee=Decimal("0"),
            financing=Decimal("0"),
            external_flow=Decimal("0"),
            currency="USD",
            observed_at=now,
            intent_id=None,
            payload_hash="7" * 64,
        )
        session.add(event)
        session.commit()
        event_id = event.id

    with Session(engine) as session:
        version = session.get(StrategyVersionRecord, strategy_id)
        assert version is not None
        version.approved = True
        try:
            session.commit()
        except SQLAlchemyError:
            session.rollback()
        else:
            raise AssertionError("Immutable strategy version update was accepted")

    with Session(engine) as session:
        persisted_event = session.get(PaperLedgerEventRecord, event_id)
        assert persisted_event is not None
        persisted_event.fee = Decimal("1")
        try:
            session.commit()
        except SQLAlchemyError:
            session.rollback()
        else:
            raise AssertionError("Immutable paper ledger update was accepted")

    engine.dispose()
    print("S5 PostgreSQL constraints, owner scoping, and immutable evidence: PASS")


if __name__ == "__main__":
    main()
