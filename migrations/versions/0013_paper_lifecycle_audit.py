"""Persist owner-scoped local-paper lifecycle audit events."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013_paper_lifecycle_audit"
down_revision: str | None = "0012_paper_report_binding"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "paper_audit_events",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("portfolio_id", sa.String(length=36), nullable=False),
        sa.Column("owner_key", sa.String(length=32), nullable=False),
        sa.Column("execution_mode", sa.String(length=16), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(length=32), nullable=False),
        sa.Column("request_id", sa.String(length=36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("execution_mode = 'simulation'", name="ck_paper_audit_mode"),
        sa.CheckConstraint(
            "event_type IN ('created', 'started', 'paused', 'replay_completed', 'replay_fault')",
            name="ck_paper_audit_event_type",
        ),
        sa.ForeignKeyConstraint(
            ["portfolio_id", "owner_key", "execution_mode"],
            [
                "paper_portfolios.id",
                "paper_portfolios.owner_key",
                "paper_portfolios.execution_mode",
            ],
            ondelete="RESTRICT",
            name="fk_paper_audit_portfolio_scope",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_paper_audit_scope_time",
        "paper_audit_events",
        ["owner_key", "execution_mode", "portfolio_id", "created_at"],
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            """
            CREATE TRIGGER prevent_paper_audit_events_mutation
            BEFORE UPDATE OR DELETE ON paper_audit_events
            FOR EACH ROW EXECUTE FUNCTION reject_immutable_evidence_mutation()
            """
        )
    elif op.get_bind().dialect.name == "sqlite":
        op.execute(
            """
            CREATE TRIGGER prevent_paper_audit_events_update
            BEFORE UPDATE ON paper_audit_events
            BEGIN SELECT RAISE(ABORT, 'immutable evidence cannot be modified'); END
            """
        )
        op.execute(
            """
            CREATE TRIGGER prevent_paper_audit_events_delete
            BEFORE DELETE ON paper_audit_events
            BEGIN SELECT RAISE(ABORT, 'immutable evidence cannot be modified'); END
            """
        )


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            "DROP TRIGGER IF EXISTS prevent_paper_audit_events_mutation ON paper_audit_events"
        )
    elif op.get_bind().dialect.name == "sqlite":
        op.execute("DROP TRIGGER IF EXISTS prevent_paper_audit_events_update")
        op.execute("DROP TRIGGER IF EXISTS prevent_paper_audit_events_delete")
    op.drop_index("ix_paper_audit_scope_time", table_name="paper_audit_events")
    op.drop_table("paper_audit_events")
