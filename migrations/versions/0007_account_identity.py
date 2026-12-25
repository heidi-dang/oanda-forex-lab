"""Scope Practice controls to a stable account identity."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_account_identity"
down_revision: str | None = "0006_execution_evidence"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("practice_runtime_control") as batch_op:
        batch_op.alter_column(
            "id",
            existing_type=sa.String(length=16),
            type_=sa.String(length=80),
            existing_nullable=False,
        )
        batch_op.add_column(sa.Column("account_hash", sa.String(length=64), nullable=True))
        batch_op.create_unique_constraint(
            "uq_practice_control_mode_account",
            ["execution_mode", "account_hash"],
        )
    op.execute(
        sa.text(
            "UPDATE practice_runtime_control SET state = "
            "CASE WHEN state = 'fault' THEN 'fault' ELSE 'paused' END, "
            "generation = generation + 1, latch_reason = "
            "CASE WHEN state = 'fault' THEN COALESCE(latch_reason, 'legacy_account_scope') "
            "ELSE 'legacy_account_scope' END, reconciliation_healthy = false, "
            "updated_at = CURRENT_TIMESTAMP"
        )
    )


def downgrade() -> None:
    with op.batch_alter_table("practice_runtime_control") as batch_op:
        batch_op.drop_constraint("uq_practice_control_mode_account", type_="unique")
        batch_op.drop_column("account_hash")
        batch_op.alter_column(
            "id",
            existing_type=sa.String(length=80),
            type_=sa.String(length=16),
            existing_nullable=False,
        )
