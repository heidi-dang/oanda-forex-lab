"""Persist immutable authoritative risk inputs and decision references."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_practice_risk_snapshots"
down_revision: str | None = "0004_research_provenance"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "practice_risk_snapshots",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column(
            "execution_mode",
            sa.String(length=16),
            nullable=False,
            server_default="practice",
        ),
        sa.Column("scope_hash", sa.String(length=64), nullable=False),
        sa.Column("account_hash", sa.String(length=64), nullable=False),
        sa.Column("snapshot_hash", sa.String(length=64), nullable=False, unique=True),
        sa.Column("control_generation", sa.Integer(), nullable=False),
        sa.Column("control_state", sa.String(length=16), nullable=False),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reconciled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("instrument", sa.String(length=16), nullable=False),
        sa.Column("strategy_id", sa.String(length=64), nullable=False),
        sa.Column("strategy_version", sa.String(length=32), nullable=False),
        sa.Column("parameter_hash", sa.String(length=64), nullable=False),
        sa.Column("risk_policy_hash", sa.String(length=64), nullable=False),
        sa.Column("strategy_frozen", sa.Boolean(), nullable=False),
        sa.Column("risk_policy_approved", sa.Boolean(), nullable=False),
        sa.Column("nav", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("day_start_nav", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column(
            "high_water_nav_adjusted",
            sa.Numeric(precision=38, scale=18),
            nullable=False,
        ),
        sa.Column(
            "cumulative_external_flows",
            sa.Numeric(precision=38, scale=18),
            nullable=False,
        ),
        sa.Column(
            "daily_external_flows",
            sa.Numeric(precision=38, scale=18),
            nullable=False,
        ),
        sa.Column(
            "open_and_reserved_stop_risk",
            sa.Numeric(precision=38, scale=18),
            nullable=False,
        ),
        sa.Column("gross_notional", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("current_margin", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column(
            "current_position_units",
            sa.Numeric(precision=38, scale=18),
            nullable=False,
        ),
        sa.Column("current_position_instrument", sa.String(length=16)),
        sa.Column("open_positions", sa.Integer(), nullable=False),
        sa.Column("order_attempts_today", sa.Integer(), nullable=False),
        sa.Column("consecutive_losses", sa.Integer(), nullable=False),
        sa.Column("quote_time", sa.DateTime(timezone=True)),
        sa.Column("price", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("spread", sa.Numeric(precision=38, scale=18)),
        sa.Column("quote_to_account_rate", sa.Numeric(precision=38, scale=18)),
        sa.Column("source_context_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "execution_mode = 'practice'",
            name="ck_practice_risk_snapshot_mode",
        ),
        sa.CheckConstraint(
            "control_state IN ('paused', 'armed', 'fault')",
            name="ck_practice_risk_snapshot_control_state",
        ),
    )
    op.create_index(
        "ix_practice_risk_snapshots_account_time",
        "practice_risk_snapshots",
        ["account_hash", "captured_at"],
    )

    with op.batch_alter_table("practice_order_intents") as batch_op:
        batch_op.add_column(sa.Column("risk_snapshot_id", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("risk_decision_hash", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("risk_evaluation_json", sa.Text(), nullable=True))
        batch_op.create_foreign_key(
            "fk_practice_intents_risk_snapshot",
            "practice_risk_snapshots",
            ["risk_snapshot_id"],
            ["id"],
            ondelete="RESTRICT",
        )

    _create_snapshot_immutability_trigger()


def downgrade() -> None:
    _drop_snapshot_immutability_trigger()
    with op.batch_alter_table("practice_order_intents") as batch_op:
        batch_op.drop_constraint("fk_practice_intents_risk_snapshot", type_="foreignkey")
        batch_op.drop_column("risk_evaluation_json")
        batch_op.drop_column("risk_decision_hash")
        batch_op.drop_column("risk_snapshot_id")
    op.drop_index(
        "ix_practice_risk_snapshots_account_time",
        table_name="practice_risk_snapshots",
    )
    op.drop_table("practice_risk_snapshots")


def _create_snapshot_immutability_trigger() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        for operation in ("UPDATE", "DELETE"):
            op.execute(
                f"CREATE TRIGGER trg_practice_risk_snapshots_{operation.lower()}_immutable "
                f"BEFORE {operation} ON practice_risk_snapshots "
                "BEGIN SELECT RAISE(ABORT, 'immutable risk snapshot'); END"
            )
        return
    if bind.dialect.name != "postgresql":
        raise RuntimeError("Risk snapshot immutability requires SQLite or PostgreSQL")
    op.execute(
        """
        CREATE FUNCTION reject_practice_risk_snapshot_change() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'immutable risk snapshot';
        END;
        $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_practice_risk_snapshots_immutable
        BEFORE UPDATE OR DELETE ON practice_risk_snapshots
        FOR EACH ROW EXECUTE FUNCTION reject_practice_risk_snapshot_change()
        """
    )


def _drop_snapshot_immutability_trigger() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        op.execute("DROP TRIGGER trg_practice_risk_snapshots_update_immutable")
        op.execute("DROP TRIGGER trg_practice_risk_snapshots_delete_immutable")
        return
    op.execute("DROP TRIGGER trg_practice_risk_snapshots_immutable ON practice_risk_snapshots")
    op.execute("DROP FUNCTION reject_practice_risk_snapshot_change()")
