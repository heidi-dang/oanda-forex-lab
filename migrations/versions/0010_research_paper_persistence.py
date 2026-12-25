"""Add scoped, durable research and local-paper persistence foundations."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010_research_paper_persistence"
down_revision: str | None = "0009_risk_reduction_intents"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_IMMUTABLE_TABLES = (
    "strategy_versions",
    "risk_policy_versions",
    "research_reports",
    "paper_ledger_events",
    "paper_equity_snapshots",
    "paper_risk_decisions",
)


def _install_immutability_guards() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(
            """
            CREATE FUNCTION reject_immutable_evidence_mutation()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            BEGIN
              RAISE EXCEPTION 'immutable evidence cannot be modified';
            END;
            $$
            """
        )
        for table in _IMMUTABLE_TABLES:
            op.execute(
                f"""
                CREATE TRIGGER prevent_{table}_mutation
                BEFORE UPDATE OR DELETE ON {table}
                FOR EACH ROW EXECUTE FUNCTION reject_immutable_evidence_mutation()
                """
            )
    elif bind.dialect.name == "sqlite":
        for table in _IMMUTABLE_TABLES:
            op.execute(
                f"""
                CREATE TRIGGER prevent_{table}_update
                BEFORE UPDATE ON {table}
                BEGIN SELECT RAISE(ABORT, 'immutable evidence cannot be modified'); END
                """
            )
            op.execute(
                f"""
                CREATE TRIGGER prevent_{table}_delete
                BEFORE DELETE ON {table}
                BEGIN SELECT RAISE(ABORT, 'immutable evidence cannot be modified'); END
                """
            )


def _restore_sqlite_research_guards() -> None:
    if op.get_bind().dialect.name != "sqlite":
        return
    op.execute(
        """
        CREATE TRIGGER trg_research_experiments_update_guard
        BEFORE UPDATE ON research_experiments
        WHEN OLD.id IS NOT NEW.id
          OR OLD.owner_key IS NOT NEW.owner_key
          OR OLD.dataset_hash IS NOT NEW.dataset_hash
          OR OLD.strategy_id IS NOT NEW.strategy_id
          OR OLD.strategy_version IS NOT NEW.strategy_version
          OR OLD.strategy_parameter_hash IS NOT NEW.strategy_parameter_hash
          OR OLD.risk_policy_hash IS NOT NEW.risk_policy_hash
          OR OLD.costs_hash IS NOT NEW.costs_hash
          OR OLD.code_revision IS NOT NEW.code_revision
          OR OLD.implementation_hash IS NOT NEW.implementation_hash
          OR OLD.dependency_lock_hash IS NOT NEW.dependency_lock_hash
          OR OLD.configuration_hash IS NOT NEW.configuration_hash
          OR OLD.configuration_json IS NOT NEW.configuration_json
          OR OLD.created_at IS NOT NEW.created_at
        BEGIN SELECT RAISE(ABORT, 'immutable experiment snapshot'); END
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_research_experiments_delete_guard
        BEFORE DELETE ON research_experiments
        BEGIN SELECT RAISE(ABORT, 'research experiments cannot be deleted'); END
        """
    )


def upgrade() -> None:
    with op.batch_alter_table("research_experiments") as batch:
        batch.create_unique_constraint("uq_research_experiment_id_owner", ["id", "owner_key"])
    # SQLite rebuilds the table during batch ALTER and drops its old immutability triggers.
    _restore_sqlite_research_guards()

    op.create_table(
        "strategy_versions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("owner_key", sa.String(length=32), nullable=False),
        sa.Column("strategy_id", sa.String(length=64), nullable=False),
        sa.Column("semantic_version", sa.String(length=32), nullable=False),
        sa.Column("parameters_json", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("approved", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("length(content_hash) = 64", name="ck_strategy_content_hash"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("content_hash"),
        sa.UniqueConstraint("id", "owner_key", name="uq_strategy_id_owner"),
        sa.UniqueConstraint(
            "owner_key", "strategy_id", "semantic_version", name="uq_strategy_owner_version"
        ),
    )
    op.create_index(
        "ix_strategy_versions_owner_created", "strategy_versions", ["owner_key", "created_at"]
    )

    op.create_table(
        "risk_policy_versions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("owner_key", sa.String(length=32), nullable=False),
        sa.Column("policy_id", sa.String(length=64), nullable=False),
        sa.Column("semantic_version", sa.String(length=32), nullable=False),
        sa.Column("policy_json", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("approved", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("length(content_hash) = 64", name="ck_risk_policy_content_hash"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("content_hash"),
        sa.UniqueConstraint("id", "owner_key", name="uq_risk_policy_id_owner"),
        sa.UniqueConstraint(
            "owner_key", "policy_id", "semantic_version", name="uq_risk_policy_owner_version"
        ),
    )
    op.create_index(
        "ix_risk_policy_versions_owner_created",
        "risk_policy_versions",
        ["owner_key", "created_at"],
    )

    op.create_table(
        "research_jobs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("owner_key", sa.String(length=32), nullable=False),
        sa.Column("execution_mode", sa.String(length=16), nullable=False),
        sa.Column("account_hash", sa.String(length=64), nullable=True),
        sa.Column("experiment_id", sa.String(length=36), nullable=False),
        sa.Column("idempotency_key_hash", sa.String(length=64), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("state", sa.String(length=24), nullable=False),
        sa.Column("progress", sa.Integer(), nullable=False),
        sa.Column("stage", sa.String(length=48), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("lease_owner", sa.String(length=64), nullable=True),
        sa.Column("lease_epoch", sa.Integer(), nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancel_requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("execution_mode = 'simulation'", name="ck_research_job_mode"),
        sa.CheckConstraint("account_hash IS NULL", name="ck_research_job_no_broker_account"),
        sa.CheckConstraint(
            "state IN ('queued', 'running', 'cancel_requested', "
            "'succeeded', 'failed', 'cancelled')",
            name="ck_research_job_state",
        ),
        sa.CheckConstraint("progress >= 0 AND progress <= 100", name="ck_research_job_progress"),
        sa.CheckConstraint("attempt >= 0 AND lease_epoch >= 0", name="ck_research_job_lease"),
        sa.ForeignKeyConstraint(
            ["experiment_id", "owner_key"],
            ["research_experiments.id", "research_experiments.owner_key"],
            name="fk_research_job_experiment_owner",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "owner_key", "execution_mode", name="uq_research_job_scope"),
        sa.UniqueConstraint(
            "owner_key",
            "execution_mode",
            "idempotency_key_hash",
            name="uq_research_job_owner_mode_idempotency",
        ),
    )
    op.create_index(
        "ix_research_jobs_owner_mode_state_created",
        "research_jobs",
        ["owner_key", "execution_mode", "state", "created_at"],
    )

    op.create_table(
        "research_reports",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("owner_key", sa.String(length=32), nullable=False),
        sa.Column("execution_mode", sa.String(length=16), nullable=False),
        sa.Column("manifest_hash", sa.String(length=64), nullable=False),
        sa.Column("artifact_hash", sa.String(length=64), nullable=False),
        sa.Column("metrics_json", sa.Text(), nullable=False),
        sa.Column("holdout_state", sa.String(length=24), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("execution_mode = 'simulation'", name="ck_research_report_mode"),
        sa.CheckConstraint(
            "holdout_state IN ('sealed', 'released', 'not_applicable')",
            name="ck_research_report_holdout_state",
        ),
        sa.ForeignKeyConstraint(
            ["job_id", "owner_key", "execution_mode"],
            ["research_jobs.id", "research_jobs.owner_key", "research_jobs.execution_mode"],
            name="fk_research_report_job_scope",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("job_id", name="uq_research_report_job"),
    )
    op.create_index(
        "ix_research_reports_owner_created", "research_reports", ["owner_key", "created_at"]
    )

    op.create_table(
        "paper_portfolios",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("owner_key", sa.String(length=32), nullable=False),
        sa.Column("execution_mode", sa.String(length=16), nullable=False),
        sa.Column("account_hash", sa.String(length=64), nullable=True),
        sa.Column("portfolio_key", sa.String(length=64), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("initial_balance", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("dataset_hash", sa.String(length=64), nullable=False),
        sa.Column("strategy_version_id", sa.String(length=36), nullable=False),
        sa.Column("risk_policy_version_id", sa.String(length=36), nullable=False),
        sa.Column("last_event_seq", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("execution_mode = 'simulation'", name="ck_paper_portfolio_mode"),
        sa.CheckConstraint("account_hash IS NULL", name="ck_paper_portfolio_no_broker_account"),
        sa.CheckConstraint(
            "state IN ('paused', 'running', 'fault')", name="ck_paper_portfolio_state"
        ),
        sa.CheckConstraint("initial_balance > 0", name="ck_paper_portfolio_balance"),
        sa.CheckConstraint(
            "generation >= 0 AND last_event_seq >= 0", name="ck_paper_portfolio_cursor"
        ),
        sa.ForeignKeyConstraint(
            ["dataset_hash"], ["dataset_manifests.dataset_hash"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["strategy_version_id", "owner_key"],
            ["strategy_versions.id", "strategy_versions.owner_key"],
            name="fk_paper_portfolio_strategy_owner",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["risk_policy_version_id", "owner_key"],
            ["risk_policy_versions.id", "risk_policy_versions.owner_key"],
            name="fk_paper_portfolio_policy_owner",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "owner_key", "execution_mode", name="uq_paper_portfolio_scope"),
        sa.UniqueConstraint(
            "owner_key", "execution_mode", "portfolio_key", name="uq_paper_portfolio_scope_key"
        ),
    )
    op.create_index(
        "ix_paper_portfolios_owner_mode_state_updated",
        "paper_portfolios",
        ["owner_key", "execution_mode", "state", "updated_at"],
    )

    op.create_table(
        "paper_ledger_events",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("portfolio_id", sa.String(length=36), nullable=False),
        sa.Column("owner_key", sa.String(length=32), nullable=False),
        sa.Column("execution_mode", sa.String(length=16), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("source_event_id", sa.String(length=64), nullable=False),
        sa.Column("event_type", sa.String(length=24), nullable=False),
        sa.Column("instrument", sa.String(length=16), nullable=True),
        sa.Column("signed_units", sa.Numeric(precision=38, scale=18), nullable=True),
        sa.Column("price", sa.Numeric(precision=38, scale=18), nullable=True),
        sa.Column("conversion_rate", sa.Numeric(precision=38, scale=18), nullable=True),
        sa.Column("fee", sa.Numeric(precision=38, scale=18), nullable=True),
        sa.Column("financing", sa.Numeric(precision=38, scale=18), nullable=True),
        sa.Column("external_flow", sa.Numeric(precision=38, scale=18), nullable=True),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("intent_id", sa.String(length=36), nullable=True),
        sa.Column("payload_hash", sa.String(length=64), nullable=False),
        sa.CheckConstraint("execution_mode = 'simulation'", name="ck_paper_event_mode"),
        sa.CheckConstraint("sequence > 0", name="ck_paper_event_sequence"),
        sa.CheckConstraint(
            "event_type IN ('intent', 'fill', 'fee', 'financing', "
            "'external_flow', 'mark', 'risk_breach')",
            name="ck_paper_event_type",
        ),
        sa.ForeignKeyConstraint(
            ["portfolio_id", "owner_key", "execution_mode"],
            [
                "paper_portfolios.id",
                "paper_portfolios.owner_key",
                "paper_portfolios.execution_mode",
            ],
            name="fk_paper_event_portfolio_scope",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("portfolio_id", "sequence", name="uq_paper_event_sequence"),
        sa.UniqueConstraint("portfolio_id", "source_event_id", name="uq_paper_event_source"),
    )
    op.create_index(
        "ix_paper_events_scope_sequence",
        "paper_ledger_events",
        ["owner_key", "execution_mode", "portfolio_id", "sequence"],
    )

    op.create_table(
        "paper_position_lots",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("portfolio_id", sa.String(length=36), nullable=False),
        sa.Column("owner_key", sa.String(length=32), nullable=False),
        sa.Column("execution_mode", sa.String(length=16), nullable=False),
        sa.Column("lot_id", sa.String(length=36), nullable=False),
        sa.Column("instrument", sa.String(length=16), nullable=False),
        sa.Column("remaining_units", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("entry_price", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_event_seq", sa.Integer(), nullable=False),
        sa.CheckConstraint("execution_mode = 'simulation'", name="ck_paper_lot_mode"),
        sa.CheckConstraint("remaining_units <> 0", name="ck_paper_lot_remaining_units"),
        sa.CheckConstraint("last_event_seq >= 0", name="ck_paper_lot_event_seq"),
        sa.ForeignKeyConstraint(
            ["portfolio_id", "owner_key", "execution_mode"],
            [
                "paper_portfolios.id",
                "paper_portfolios.owner_key",
                "paper_portfolios.execution_mode",
            ],
            name="fk_paper_lot_portfolio_scope",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("portfolio_id", "lot_id", name="uq_paper_lot_portfolio_id"),
    )
    op.create_index(
        "ix_paper_lots_scope_instrument",
        "paper_position_lots",
        ["owner_key", "execution_mode", "instrument"],
    )

    op.create_table(
        "paper_equity_snapshots",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("portfolio_id", sa.String(length=36), nullable=False),
        sa.Column("owner_key", sa.String(length=32), nullable=False),
        sa.Column("execution_mode", sa.String(length=16), nullable=False),
        sa.Column("event_seq", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("balance", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("nav", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("unrealized", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("margin_used", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("high_water_nav", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("source_mark_id", sa.String(length=64), nullable=True),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("execution_mode = 'simulation'", name="ck_paper_equity_mode"),
        sa.CheckConstraint("event_seq >= 0", name="ck_paper_equity_event_seq"),
        sa.ForeignKeyConstraint(
            ["portfolio_id", "owner_key", "execution_mode"],
            [
                "paper_portfolios.id",
                "paper_portfolios.owner_key",
                "paper_portfolios.execution_mode",
            ],
            name="fk_paper_equity_portfolio_scope",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("portfolio_id", "event_seq", name="uq_paper_equity_cursor"),
    )
    op.create_index(
        "ix_paper_equity_scope_time",
        "paper_equity_snapshots",
        ["owner_key", "execution_mode", "captured_at"],
    )

    op.create_table(
        "paper_risk_decisions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("portfolio_id", sa.String(length=36), nullable=False),
        sa.Column("owner_key", sa.String(length=32), nullable=False),
        sa.Column("execution_mode", sa.String(length=16), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("event_seq", sa.Integer(), nullable=False),
        sa.Column("risk_policy_version_id", sa.String(length=36), nullable=False),
        sa.Column("snapshot_hash", sa.String(length=64), nullable=False),
        sa.Column("input_hash", sa.String(length=64), nullable=False),
        sa.Column("decision", sa.String(length=24), nullable=False),
        sa.Column("reason_codes_json", sa.Text(), nullable=False),
        sa.Column("signed_units", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("execution_mode = 'simulation'", name="ck_paper_risk_mode"),
        sa.CheckConstraint(
            "decision IN ('approved', 'rejected', 'risk_reducing')",
            name="ck_paper_risk_decision",
        ),
        sa.CheckConstraint("event_seq >= 0 AND generation >= 0", name="ck_paper_risk_cursor"),
        sa.ForeignKeyConstraint(
            ["portfolio_id", "owner_key", "execution_mode"],
            [
                "paper_portfolios.id",
                "paper_portfolios.owner_key",
                "paper_portfolios.execution_mode",
            ],
            name="fk_paper_risk_portfolio_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["risk_policy_version_id", "owner_key"],
            ["risk_policy_versions.id", "risk_policy_versions.owner_key"],
            name="fk_paper_risk_policy_owner",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("portfolio_id", "snapshot_hash", name="uq_paper_risk_snapshot"),
    )
    op.create_index(
        "ix_paper_risk_scope_time",
        "paper_risk_decisions",
        ["owner_key", "execution_mode", "observed_at"],
    )

    _install_immutability_guards()


def downgrade() -> None:
    bind = op.get_bind()
    for table in reversed(
        (
            "strategy_versions",
            "risk_policy_versions",
            "research_jobs",
            "research_reports",
            "paper_portfolios",
            "paper_ledger_events",
            "paper_position_lots",
            "paper_equity_snapshots",
            "paper_risk_decisions",
        )
    ):
        count = bind.execute(sa.text(f"SELECT count(*) FROM {table}")).scalar_one()
        if count:
            raise RuntimeError(
                f"Refusing to downgrade {revision}: {table} contains data; "
                "restore a reviewed backup instead."
            )

    if bind.dialect.name == "postgresql":
        for table in _IMMUTABLE_TABLES:
            op.execute(f"DROP TRIGGER IF EXISTS prevent_{table}_mutation ON {table}")
        op.execute("DROP FUNCTION IF EXISTS reject_immutable_evidence_mutation()")
    elif bind.dialect.name == "sqlite":
        for table in _IMMUTABLE_TABLES:
            op.execute(f"DROP TRIGGER IF EXISTS prevent_{table}_update")
            op.execute(f"DROP TRIGGER IF EXISTS prevent_{table}_delete")

    for table in (
        "paper_risk_decisions",
        "paper_equity_snapshots",
        "paper_position_lots",
        "paper_ledger_events",
        "paper_portfolios",
        "research_reports",
        "research_jobs",
        "risk_policy_versions",
        "strategy_versions",
    ):
        op.drop_table(table)

    with op.batch_alter_table("research_experiments") as batch:
        batch.drop_constraint("uq_research_experiment_id_owner", type_="unique")
    _restore_sqlite_research_guards()
