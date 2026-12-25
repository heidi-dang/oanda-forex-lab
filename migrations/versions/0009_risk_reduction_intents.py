"""Persist scoped, expiring Practice risk-reduction previews."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_risk_reduction_intents"
down_revision: str | None = "0008_account_scoped_audit"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "practice_risk_reduction_intents",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("execution_mode", sa.String(length=16), nullable=False),
        sa.Column("account_hash", sa.String(length=64), nullable=False),
        sa.Column("action", sa.String(length=24), nullable=False),
        sa.Column("idempotency_key_hash", sa.String(length=64), nullable=False),
        sa.Column("plan_hash", sa.String(length=64), nullable=False),
        sa.Column("plan_json", sa.Text(), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("dispatch_cutoff_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("result_code", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "execution_mode = 'practice'",
            name="ck_practice_reduction_mode",
        ),
        sa.CheckConstraint(
            "action IN ('cancel_order', 'close_trade', 'flatten')",
            name="ck_practice_reduction_action",
        ),
        sa.CheckConstraint(
            "state IN ('previewed', 'submitting', 'completed', 'partial', 'unknown', 'expired')",
            name="ck_practice_reduction_state",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "account_hash",
            "idempotency_key_hash",
            name="uq_practice_reduction_account_idempotency",
        ),
    )
    op.create_index(
        "ix_practice_reduction_account_created",
        "practice_risk_reduction_intents",
        ["account_hash", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_practice_reduction_account_created",
        table_name="practice_risk_reduction_intents",
    )
    op.drop_table("practice_risk_reduction_intents")
