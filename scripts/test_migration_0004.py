"""Verify legacy-data preservation and execution-account migration safety."""

from __future__ import annotations

from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import DBAPIError

from backend.core.config import Settings
from backend.storage.database import create_database_engine

LEGACY_HASH = "a" * 64
LEGACY_TIME = "2026-01-05T00:00:00+00:00"
EXPERIMENT_ID = "00000000-0000-4000-8000-000000000004"
TRIAL_ID = "00000000-0000-4000-8000-000000000005"
RELEASE_ID = "00000000-0000-4000-8000-000000000006"
EVENT_ID = "00000000-0000-4000-8000-000000000007"


def main() -> None:
    settings = Settings()
    engine = create_database_engine(settings)
    if engine is None:
        raise RuntimeError("DATABASE_URL is required for the migration compatibility drill")
    with engine.connect() as connection:
        revision = connection.scalar(text("SELECT version_num FROM alembic_version"))
        if revision != "0003_practice_execution":
            raise RuntimeError("Migration compatibility drill must start at revision 0003")
        connection.execute(
            text(
                "INSERT INTO dataset_manifests "
                "(dataset_hash, source, instrument, granularity, candle_count, start_time, "
                "end_time, price_components, alignment_timezone, created_at) "
                "VALUES (:hash, 'synthetic_fixture', 'EUR_USD', 'M15', 1, :time, :time, "
                "'MBA', 'UTC', :time)"
            ),
            {"hash": LEGACY_HASH, "time": LEGACY_TIME},
        )
        connection.execute(
            text(
                "INSERT INTO market_candles "
                "(instrument, granularity, candle_time, source, alignment_timezone, "
                "bid_open, bid_high, bid_low, bid_close, ask_open, ask_high, ask_low, "
                "ask_close, mid_open, mid_high, mid_low, mid_close, volume, complete, "
                "dataset_hash, ingested_at) "
                "VALUES ('EUR_USD', 'M15', :time, 'synthetic_fixture', 'UTC', "
                "1.1, 1.2, 1.0, 1.1, 1.1002, 1.2002, 1.0002, 1.1002, 1.1001, "
                "1.2001, 1.0001, 1.1001, 10, true, :hash, :time)"
            ),
            {"hash": LEGACY_HASH, "time": LEGACY_TIME},
        )
        connection.execute(
            text(
                "INSERT INTO practice_runtime_control "
                "(id, execution_mode, state, generation, latch_reason, last_transaction_id, "
                "last_reconciled_at, reconciliation_healthy, updated_at) "
                "VALUES ('practice', 'practice', 'armed', 4, NULL, '77', :time, true, :time)"
            ),
            {"time": LEGACY_TIME},
        )
        connection.commit()

    config = Config("alembic.ini")
    command.upgrade(config, "head")
    _verify_execution_evidence_schema(engine)
    _verify_account_identity_quarantine(engine)
    _verify_practice_risk_snapshot(engine)
    with engine.connect() as connection:
        manifest = connection.execute(
            text(
                "SELECT quality_status, quality_flags_json, calendar_version, "
                "calendar_definition_json FROM dataset_manifests WHERE dataset_hash = :hash"
            ),
            {"hash": LEGACY_HASH},
        ).one()
        candle_count = connection.scalar(
            text("SELECT count(*) FROM market_candles WHERE dataset_hash = :hash"),
            {"hash": LEGACY_HASH},
        )
        immutable_count = connection.scalar(
            text("SELECT count(*) FROM dataset_candles WHERE dataset_hash = :hash"),
            {"hash": LEGACY_HASH},
        )
    assert manifest == (
        "legacy_unassessed",
        "{}",
        "legacy-unclassified",
        "{}",
    )
    assert candle_count == 1
    assert immutable_count == 0

    _expect_blocked(
        engine,
        "UPDATE dataset_manifests SET calendar_version = 'changed' WHERE dataset_hash = :hash",
        {"hash": LEGACY_HASH},
        expected_message="immutable research record",
    )
    _expect_blocked(
        engine,
        "DELETE FROM dataset_manifests WHERE dataset_hash = :hash",
        {"hash": LEGACY_HASH},
        expected_message="immutable research record",
    )
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO dataset_candles (dataset_hash, candle_time, volume, complete) "
                "VALUES (:hash, :time, 10, true)"
            ),
            {"hash": LEGACY_HASH, "time": LEGACY_TIME},
        )
        connection.execute(
            text(
                "INSERT INTO research_experiments "
                "(id, owner_key, state, dataset_hash, strategy_id, strategy_version, "
                "strategy_parameter_hash, risk_policy_hash, costs_hash, code_revision, "
                "implementation_hash, dependency_lock_hash, configuration_hash, "
                "configuration_json, trial_count, version, created_at) "
                "VALUES (:id, :owner, 'development', :hash, 'SYNTHETIC', '1.0.0', "
                ":strategy_hash, :risk_hash, :costs_hash, NULL, :implementation_hash, "
                ":lock_hash, :configuration_hash, '{}', 0, 1, :time)"
            ),
            {
                "id": EXPERIMENT_ID,
                "owner": "b" * 32,
                "hash": LEGACY_HASH,
                "strategy_hash": "c" * 64,
                "risk_hash": "d" * 64,
                "costs_hash": "e" * 64,
                "implementation_hash": "f" * 64,
                "lock_hash": "1" * 64,
                "configuration_hash": "2" * 64,
                "time": LEGACY_TIME,
            },
        )
        connection.execute(
            text(
                "INSERT INTO research_trials "
                "(id, experiment_id, trial_number, state, input_hash, created_at) "
                "VALUES (:id, :experiment, 1, 'started', :input_hash, :time)"
            ),
            {
                "id": TRIAL_ID,
                "experiment": EXPERIMENT_ID,
                "input_hash": "3" * 64,
                "time": LEGACY_TIME,
            },
        )
        connection.execute(
            text(
                "INSERT INTO research_experiment_events "
                "(id, experiment_id, actor_owner_key, event_type, context_json, created_at) "
                "VALUES (:id, :experiment, :owner, 'created', '{}', :time)"
            ),
            {
                "id": EVENT_ID,
                "experiment": EXPERIMENT_ID,
                "owner": "b" * 32,
                "time": LEGACY_TIME,
            },
        )

    _expect_blocked(
        engine,
        "UPDATE dataset_candles SET volume = 11 WHERE dataset_hash = :hash",
        {"hash": LEGACY_HASH},
        expected_message="immutable research record",
    )
    _expect_blocked(
        engine,
        "DELETE FROM dataset_candles WHERE dataset_hash = :hash",
        {"hash": LEGACY_HASH},
        expected_message="immutable research record",
    )
    _expect_blocked(
        engine,
        "UPDATE research_experiments SET configuration_json = :configuration WHERE id = :id",
        {"configuration": '{"changed":true}', "id": EXPERIMENT_ID},
        expected_message="immutable experiment snapshot",
    )
    _expect_blocked(
        engine,
        "UPDATE research_trials SET input_hash = :hash WHERE id = :id",
        {"hash": "4" * 64, "id": TRIAL_ID},
        expected_message="immutable trial input",
    )
    _expect_blocked(
        engine,
        "DELETE FROM research_trials WHERE id = :id",
        {"id": TRIAL_ID},
        expected_message="research trials cannot be deleted",
    )
    _expect_blocked(
        engine,
        "UPDATE research_experiment_events SET event_type = 'changed' WHERE id = :id",
        {"id": EVENT_ID},
        expected_message="immutable research record",
    )

    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE research_trials SET state = 'failed', error_code = 'DRILL', "
                "completed_at = :time WHERE id = :id"
            ),
            {"time": LEGACY_TIME, "id": TRIAL_ID},
        )
        connection.execute(
            text("UPDATE research_experiments SET state = 'frozen' WHERE id = :id"),
            {"id": EXPERIMENT_ID},
        )
        connection.execute(
            text(
                "INSERT INTO holdout_releases "
                "(id, experiment_id, owner_key, auth_session_id, authenticated_at, released_at) "
                "VALUES (:id, :experiment, :owner, :session, :time, :time)"
            ),
            {
                "id": RELEASE_ID,
                "experiment": EXPERIMENT_ID,
                "owner": "b" * 32,
                "session": "00000000-0000-4000-8000-000000000008",
                "time": LEGACY_TIME,
            },
        )
    _expect_blocked(
        engine,
        "DELETE FROM holdout_releases WHERE experiment_id = :id",
        {"id": EXPERIMENT_ID},
        expected_message="immutable research record",
    )
    engine.dispose()


def _verify_practice_risk_snapshot(engine: Engine) -> None:
    snapshot_id = "synthetic-risk-snapshot-migration-drill"
    snapshot_hash = "9" * 64
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO practice_risk_snapshots "
                "(id, execution_mode, scope_hash, account_hash, snapshot_hash, "
                "control_generation, control_state, captured_at, reconciled_at, instrument, "
                "strategy_id, strategy_version, parameter_hash, risk_policy_hash, nav, "
                "strategy_frozen, risk_policy_approved, "
                "day_start_nav, high_water_nav_adjusted, cumulative_external_flows, "
                "daily_external_flows, open_and_reserved_stop_risk, gross_notional, "
                "current_margin, current_position_units, current_position_instrument, "
                "open_positions, order_attempts_today, consecutive_losses, quote_time, price, "
                "spread, quote_to_account_rate, source_context_json, created_at) "
                "VALUES (:id, 'practice', :scope_hash, :account_hash, :snapshot_hash, 3, "
                "'armed', :time, :time, 'EUR_USD', 'SYNTHETIC', '1.0.0', :parameter_hash, "
                ":policy_hash, 10000, true, true, 10000, 10000, 0, 0, 0, 0, 0, 0, NULL, 0, 0, 0, "
                ":time, 1.1, 0.0001, 1, '{}', :time)"
            ),
            {
                "id": snapshot_id,
                "scope_hash": "7" * 64,
                "account_hash": "8" * 64,
                "snapshot_hash": snapshot_hash,
                "parameter_hash": "5" * 64,
                "policy_hash": "6" * 64,
                "time": LEGACY_TIME,
            },
        )
    _expect_blocked(
        engine,
        "UPDATE practice_risk_snapshots SET nav = 999999 WHERE id = :id",
        {"id": snapshot_id},
        expected_message="immutable risk snapshot",
    )
    _expect_blocked(
        engine,
        "DELETE FROM practice_risk_snapshots WHERE id = :id",
        {"id": snapshot_id},
        expected_message="immutable risk snapshot",
    )


def _verify_execution_evidence_schema(engine: Engine) -> None:
    inspector = inspect(engine)
    assert "practice_risk_reduction_intents" in inspector.get_table_names()
    control_columns = {
        column["name"] for column in inspector.get_columns("practice_runtime_control")
    }
    intent_columns = {column["name"] for column in inspector.get_columns("practice_order_intents")}
    audit_columns = {column["name"] for column in inspector.get_columns("audit_events")}
    required_control_columns = {
        "account_hash",
        "last_account_currency",
        "last_account_balance",
        "last_account_nav",
        "last_account_unrealized_pl",
        "last_account_realized_pl",
        "last_account_financing",
        "last_account_commission",
        "last_account_guaranteed_fees",
        "last_account_margin_used",
        "last_account_margin_available",
    }
    assert required_control_columns <= control_columns
    assert "dispatch_cutoff_at" in intent_columns
    assert "account_hash" in audit_columns


def _verify_account_identity_quarantine(engine: Engine) -> None:
    with engine.connect() as connection:
        legacy_control = connection.execute(
            text(
                "SELECT id, account_hash, state, generation, latch_reason, last_transaction_id, "
                "reconciliation_healthy, last_account_balance "
                "FROM practice_runtime_control WHERE id = 'practice'"
            )
        ).one()
    assert legacy_control == (
        "practice",
        None,
        "paused",
        5,
        "legacy_account_scope",
        "77",
        False,
        None,
    )


def _expect_blocked(
    engine: Engine,
    statement: str,
    parameters: dict[str, str],
    *,
    expected_message: str,
) -> None:
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.execute(text(statement), parameters)
        except DBAPIError as error:
            transaction.rollback()
            if expected_message in str(error.orig):
                return
            raise AssertionError("Database rejected a write for an unexpected reason") from None
        transaction.rollback()
    raise AssertionError(f"Database immutability trigger did not reject: {statement}")


if __name__ == "__main__":
    main()
