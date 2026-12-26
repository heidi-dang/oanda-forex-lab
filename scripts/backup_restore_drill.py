"""Seed a synthetic open paper position for the PostgreSQL backup/restore drill."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha256
from uuid import uuid4

from sqlalchemy import select

from backend.core.config import Settings
from backend.storage.database import create_database_engine, create_session_factory
from backend.storage.models import (
    DatasetManifestRecord,
    PaperEquitySnapshotRecord,
    PaperLedgerEventRecord,
    PaperPortfolioRecord,
    PaperPositionLotRecord,
    RiskPolicyVersionRecord,
    StrategyVersionRecord,
)

DRILL_PORTFOLIO_KEY = "backup-restore-drill"
DRILL_OWNER_KEY = sha256(b"synthetic-backup-restore-owner").hexdigest()[:32]


def _hash(value: bytes) -> str:
    return sha256(value).hexdigest()


def seed_open_paper_position() -> None:
    settings = Settings()
    if settings.app_env != "test":
        raise SystemExit("The backup/restore drill only runs with APP_ENV=test")

    engine = create_database_engine(settings)
    if engine is None or engine.dialect.name != "postgresql":
        raise SystemExit("The backup/restore drill requires its PostgreSQL test database")
    if engine.url.database != "oanda_test":
        engine.dispose()
        raise SystemExit("The backup/restore drill only writes to oanda_test")

    sessions = create_session_factory(engine)
    if sessions is None:
        engine.dispose()
        raise SystemExit("The test database session factory is unavailable")

    now = datetime.now(UTC)
    dataset_hash = _hash(b"synthetic-backup-restore-dataset")
    strategy_id = str(uuid4())
    policy_id = str(uuid4())
    portfolio_id = str(uuid4())
    lot_id = str(uuid4())
    event_id = str(uuid4())
    source_event_id = "backup-restore-open-position-v1"

    try:
        with sessions.begin() as db:
            existing = db.scalar(
                select(PaperPortfolioRecord.id).where(
                    PaperPortfolioRecord.owner_key == DRILL_OWNER_KEY,
                    PaperPortfolioRecord.execution_mode == "simulation",
                    PaperPortfolioRecord.portfolio_key == DRILL_PORTFOLIO_KEY,
                )
            )
            if existing is not None:
                raise SystemExit("The backup/restore drill seed already exists")

            db.add_all(
                (
                    DatasetManifestRecord(
                        dataset_hash=dataset_hash,
                        source="synthetic",
                        instrument="EUR_USD",
                        granularity="H1",
                        candle_count=1,
                        start_time=now,
                        end_time=now,
                        price_components="MBA",
                        alignment_timezone="UTC",
                        quality_status="validated",
                        quality_flags_json="[]",
                        calendar_version="synthetic-recovery-drill-v1",
                        calendar_definition_json="{}",
                        created_at=now,
                    ),
                    StrategyVersionRecord(
                        id=strategy_id,
                        owner_key=DRILL_OWNER_KEY,
                        strategy_id="synthetic-recovery-drill",
                        semantic_version="1.0.0",
                        parameters_json="{}",
                        content_hash=_hash(b"synthetic-recovery-strategy-v1"),
                        approved=True,
                        created_at=now,
                    ),
                    RiskPolicyVersionRecord(
                        id=policy_id,
                        owner_key=DRILL_OWNER_KEY,
                        policy_id="synthetic-recovery-policy",
                        semantic_version="1.0.0",
                        policy_json="{}",
                        content_hash=_hash(b"synthetic-recovery-policy-v1"),
                        approved=True,
                        created_at=now,
                    ),
                )
            )
            db.flush()

            db.add_all(
                (
                    PaperPortfolioRecord(
                        id=portfolio_id,
                        owner_key=DRILL_OWNER_KEY,
                        execution_mode="simulation",
                        account_hash=None,
                        portfolio_key=DRILL_PORTFOLIO_KEY,
                        currency="AUD",
                        initial_balance=Decimal("10000"),
                        state="paused",
                        generation=1,
                        dataset_hash=dataset_hash,
                        strategy_version_id=strategy_id,
                        risk_policy_version_id=policy_id,
                        research_report_id=None,
                        case_key="synthetic-open-position",
                        replay_event_count=1,
                        last_event_seq=1,
                        created_at=now,
                        updated_at=now,
                    ),
                )
            )
            db.flush()

            db.add_all(
                (
                    PaperLedgerEventRecord(
                        id=event_id,
                        portfolio_id=portfolio_id,
                        owner_key=DRILL_OWNER_KEY,
                        execution_mode="simulation",
                        sequence=1,
                        source_event_id=source_event_id,
                        event_type="fill",
                        instrument="EUR_USD",
                        signed_units=Decimal("1000"),
                        price=Decimal("1.08"),
                        conversion_rate=Decimal("1"),
                        fee=Decimal("0"),
                        financing=Decimal("0"),
                        currency="AUD",
                        observed_at=now,
                        payload_hash=_hash(b"synthetic-open-position-fill-v1"),
                    ),
                    PaperPositionLotRecord(
                        id=str(uuid4()),
                        portfolio_id=portfolio_id,
                        owner_key=DRILL_OWNER_KEY,
                        execution_mode="simulation",
                        lot_id=lot_id,
                        instrument="EUR_USD",
                        remaining_units=Decimal("1000"),
                        entry_price=Decimal("1.08"),
                        opened_at=now,
                        last_event_seq=1,
                    ),
                    PaperEquitySnapshotRecord(
                        id=str(uuid4()),
                        portfolio_id=portfolio_id,
                        owner_key=DRILL_OWNER_KEY,
                        execution_mode="simulation",
                        event_seq=1,
                        currency="AUD",
                        balance=Decimal("10000"),
                        nav=Decimal("10000"),
                        unrealized=Decimal("0"),
                        margin_used=Decimal("0"),
                        high_water_nav=Decimal("10000"),
                        source_mark_id=source_event_id,
                        captured_at=now,
                    ),
                )
            )
    finally:
        engine.dispose()

    print("Seeded one synthetic open paper position for backup/restore verification.")


def main() -> None:
    seed_open_paper_position()


if __name__ == "__main__":
    main()
