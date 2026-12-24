"""Preserve immutable datasets and owner-controlled research lifecycle."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_research_provenance"
down_revision: str | None = "0003_practice_execution"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "dataset_manifests",
        sa.Column(
            "quality_status",
            sa.String(length=24),
            nullable=False,
            server_default="legacy_unassessed",
        ),
    )
    op.add_column(
        "dataset_manifests",
        sa.Column(
            "quality_flags_json",
            sa.Text(),
            nullable=False,
            server_default="{}",
        ),
    )
    op.add_column(
        "dataset_manifests",
        sa.Column(
            "calendar_version",
            sa.String(length=64),
            nullable=False,
            server_default="legacy-unclassified",
        ),
    )
    op.add_column(
        "dataset_manifests",
        sa.Column(
            "calendar_definition_json",
            sa.Text(),
            nullable=False,
            server_default="{}",
        ),
    )
    op.create_table(
        "dataset_candles",
        sa.Column("dataset_hash", sa.String(length=64), nullable=False),
        sa.Column("candle_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("bid_open", sa.Numeric(precision=24, scale=12)),
        sa.Column("bid_high", sa.Numeric(precision=24, scale=12)),
        sa.Column("bid_low", sa.Numeric(precision=24, scale=12)),
        sa.Column("bid_close", sa.Numeric(precision=24, scale=12)),
        sa.Column("ask_open", sa.Numeric(precision=24, scale=12)),
        sa.Column("ask_high", sa.Numeric(precision=24, scale=12)),
        sa.Column("ask_low", sa.Numeric(precision=24, scale=12)),
        sa.Column("ask_close", sa.Numeric(precision=24, scale=12)),
        sa.Column("mid_open", sa.Numeric(precision=24, scale=12)),
        sa.Column("mid_high", sa.Numeric(precision=24, scale=12)),
        sa.Column("mid_low", sa.Numeric(precision=24, scale=12)),
        sa.Column("mid_close", sa.Numeric(precision=24, scale=12)),
        sa.Column("volume", sa.Integer(), nullable=False),
        sa.Column("complete", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(
            ["dataset_hash"],
            ["dataset_manifests.dataset_hash"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("dataset_hash", "candle_time"),
    )
    op.create_index("ix_dataset_candles_time", "dataset_candles", ["candle_time"])
    op.create_table(
        "research_experiments",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("owner_key", sa.String(length=32), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("dataset_hash", sa.String(length=64), nullable=False),
        sa.Column("strategy_id", sa.String(length=64), nullable=False),
        sa.Column("strategy_version", sa.String(length=32), nullable=False),
        sa.Column("strategy_parameter_hash", sa.String(length=64), nullable=False),
        sa.Column("risk_policy_hash", sa.String(length=64), nullable=False),
        sa.Column("costs_hash", sa.String(length=64), nullable=False),
        sa.Column("code_revision", sa.String(length=40)),
        sa.Column("implementation_hash", sa.String(length=64), nullable=False),
        sa.Column("dependency_lock_hash", sa.String(length=64), nullable=False),
        sa.Column("configuration_hash", sa.String(length=64), nullable=False),
        sa.Column("configuration_json", sa.Text(), nullable=False),
        sa.Column("trial_count", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("frozen_at", sa.DateTime(timezone=True)),
        sa.Column("holdout_released_at", sa.DateTime(timezone=True)),
        sa.Column("retired_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "state IN ('development', 'frozen', 'released', 'retired')",
            name="ck_research_experiment_state",
        ),
        sa.ForeignKeyConstraint(
            ["dataset_hash"],
            ["dataset_manifests.dataset_hash"],
            ondelete="RESTRICT",
        ),
    )
    op.create_index(
        "ix_research_experiments_owner_state",
        "research_experiments",
        ["owner_key", "state", "created_at"],
    )
    op.create_table(
        "research_trials",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("experiment_id", sa.String(length=36), nullable=False),
        sa.Column("trial_number", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("input_hash", sa.String(length=64), nullable=False),
        sa.Column("report_id", sa.String(length=64)),
        sa.Column("error_code", sa.String(length=64)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "state IN ('started', 'succeeded', 'failed', 'cancelled')",
            name="ck_research_trial_state",
        ),
        sa.ForeignKeyConstraint(
            ["experiment_id"], ["research_experiments.id"], ondelete="RESTRICT"
        ),
        sa.UniqueConstraint("experiment_id", "trial_number", name="uq_research_trial_number"),
    )
    op.create_index(
        "ix_research_trials_experiment_created",
        "research_trials",
        ["experiment_id", "created_at"],
    )
    op.create_table(
        "holdout_releases",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("experiment_id", sa.String(length=36), nullable=False, unique=True),
        sa.Column("owner_key", sa.String(length=32), nullable=False),
        sa.Column("auth_session_id", sa.String(length=36), nullable=False),
        sa.Column("authenticated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["experiment_id"], ["research_experiments.id"], ondelete="RESTRICT"
        ),
    )
    op.create_table(
        "research_experiment_events",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("experiment_id", sa.String(length=36), nullable=False),
        sa.Column("actor_owner_key", sa.String(length=32), nullable=False),
        sa.Column("event_type", sa.String(length=32), nullable=False),
        sa.Column("context_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["experiment_id"], ["research_experiments.id"], ondelete="RESTRICT"
        ),
    )
    op.create_index(
        "ix_research_experiment_events_experiment_time",
        "research_experiment_events",
        ["experiment_id", "created_at"],
    )
    _create_immutability_triggers()


def downgrade() -> None:
    _drop_immutability_triggers()
    op.drop_index(
        "ix_research_experiment_events_experiment_time",
        table_name="research_experiment_events",
    )
    op.drop_table("research_experiment_events")
    op.drop_table("holdout_releases")
    op.drop_index("ix_research_trials_experiment_created", table_name="research_trials")
    op.drop_table("research_trials")
    op.drop_index("ix_research_experiments_owner_state", table_name="research_experiments")
    op.drop_table("research_experiments")
    op.drop_index("ix_dataset_candles_time", table_name="dataset_candles")
    op.drop_table("dataset_candles")
    op.drop_column("dataset_manifests", "calendar_definition_json")
    op.drop_column("dataset_manifests", "calendar_version")
    op.drop_column("dataset_manifests", "quality_flags_json")
    op.drop_column("dataset_manifests", "quality_status")


def _create_immutability_triggers() -> None:
    bind = op.get_bind()
    immutable_tables = (
        "dataset_manifests",
        "dataset_candles",
        "holdout_releases",
        "research_experiment_events",
    )
    if bind.dialect.name == "sqlite":
        for table in immutable_tables:
            for operation in ("UPDATE", "DELETE"):
                suffix = operation.lower()
                op.execute(
                    f"CREATE TRIGGER trg_{table}_{suffix}_immutable "
                    f"BEFORE {operation} ON {table} "
                    "BEGIN SELECT RAISE(ABORT, 'immutable research record'); END"
                )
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
        op.execute(
            """
            CREATE TRIGGER trg_research_trials_update_guard
            BEFORE UPDATE ON research_trials
            WHEN OLD.id IS NOT NEW.id
              OR OLD.experiment_id IS NOT NEW.experiment_id
              OR OLD.trial_number IS NOT NEW.trial_number
              OR OLD.input_hash IS NOT NEW.input_hash
              OR OLD.created_at IS NOT NEW.created_at
            BEGIN SELECT RAISE(ABORT, 'immutable trial input'); END
            """
        )
        op.execute(
            """
            CREATE TRIGGER trg_research_trials_delete_guard
            BEFORE DELETE ON research_trials
            BEGIN SELECT RAISE(ABORT, 'research trials cannot be deleted'); END
            """
        )
        return
    if bind.dialect.name != "postgresql":
        raise RuntimeError("Research immutability triggers require SQLite or PostgreSQL")

    op.execute(
        """
        CREATE FUNCTION reject_immutable_record_change() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'immutable research record';
        END;
        $$
        """
    )
    for table in immutable_tables:
        op.execute(
            f"CREATE TRIGGER trg_{table}_immutable "
            f"BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION reject_immutable_record_change()"
        )
    op.execute(
        """
        CREATE FUNCTION guard_research_experiment_snapshot() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'research experiments cannot be deleted';
            END IF;
            IF ROW(
                OLD.id, OLD.owner_key, OLD.dataset_hash, OLD.strategy_id,
                OLD.strategy_version, OLD.strategy_parameter_hash, OLD.risk_policy_hash,
                OLD.costs_hash, OLD.code_revision, OLD.implementation_hash,
                OLD.dependency_lock_hash, OLD.configuration_hash, OLD.configuration_json,
                OLD.created_at
            ) IS DISTINCT FROM ROW(
                NEW.id, NEW.owner_key, NEW.dataset_hash, NEW.strategy_id,
                NEW.strategy_version, NEW.strategy_parameter_hash, NEW.risk_policy_hash,
                NEW.costs_hash, NEW.code_revision, NEW.implementation_hash,
                NEW.dependency_lock_hash, NEW.configuration_hash, NEW.configuration_json,
                NEW.created_at
            ) THEN
                RAISE EXCEPTION 'immutable experiment snapshot';
            END IF;
            RETURN NEW;
        END;
        $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_research_experiments_guard
        BEFORE UPDATE OR DELETE ON research_experiments
        FOR EACH ROW EXECUTE FUNCTION guard_research_experiment_snapshot()
        """
    )
    op.execute(
        """
        CREATE FUNCTION guard_research_trial_input() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'research trials cannot be deleted';
            END IF;
            IF ROW(OLD.id, OLD.experiment_id, OLD.trial_number, OLD.input_hash, OLD.created_at)
               IS DISTINCT FROM
               ROW(NEW.id, NEW.experiment_id, NEW.trial_number, NEW.input_hash, NEW.created_at)
            THEN
                RAISE EXCEPTION 'immutable trial input';
            END IF;
            RETURN NEW;
        END;
        $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_research_trials_guard
        BEFORE UPDATE OR DELETE ON research_trials
        FOR EACH ROW EXECUTE FUNCTION guard_research_trial_input()
        """
    )


def _drop_immutability_triggers() -> None:
    bind = op.get_bind()
    immutable_tables = (
        "dataset_manifests",
        "dataset_candles",
        "holdout_releases",
        "research_experiment_events",
    )
    if bind.dialect.name == "sqlite":
        for table in immutable_tables:
            for operation in ("update", "delete"):
                op.execute(f"DROP TRIGGER trg_{table}_{operation}_immutable")
        op.execute("DROP TRIGGER trg_research_experiments_update_guard")
        op.execute("DROP TRIGGER trg_research_experiments_delete_guard")
        op.execute("DROP TRIGGER trg_research_trials_update_guard")
        op.execute("DROP TRIGGER trg_research_trials_delete_guard")
        return
    for table in immutable_tables:
        op.execute(f"DROP TRIGGER trg_{table}_immutable ON {table}")
    op.execute("DROP TRIGGER trg_research_experiments_guard ON research_experiments")
    op.execute("DROP TRIGGER trg_research_trials_guard ON research_trials")
    op.execute("DROP FUNCTION guard_research_experiment_snapshot()")
    op.execute("DROP FUNCTION guard_research_trial_input()")
    op.execute("DROP FUNCTION reject_immutable_record_change()")
