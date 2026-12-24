"""Persist dispatch cutoffs and last reconciled account balances."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_execution_evidence"
down_revision: str | None = "0005_practice_risk_snapshots"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CONTROL_COLUMNS = (
    sa.Column("last_account_currency", sa.String(length=3), nullable=True),
    sa.Column("last_account_balance", sa.Numeric(precision=38, scale=18), nullable=True),
    sa.Column("last_account_nav", sa.Numeric(precision=38, scale=18), nullable=True),
    sa.Column("last_account_unrealized_pl", sa.Numeric(precision=38, scale=18), nullable=True),
    sa.Column("last_account_realized_pl", sa.Numeric(precision=38, scale=18), nullable=True),
    sa.Column("last_account_financing", sa.Numeric(precision=38, scale=18), nullable=True),
    sa.Column("last_account_commission", sa.Numeric(precision=38, scale=18), nullable=True),
    sa.Column("last_account_guaranteed_fees", sa.Numeric(precision=38, scale=18), nullable=True),
    sa.Column("last_account_margin_used", sa.Numeric(precision=38, scale=18), nullable=True),
    sa.Column("last_account_margin_available", sa.Numeric(precision=38, scale=18), nullable=True),
)


def upgrade() -> None:
    with op.batch_alter_table("practice_runtime_control") as batch_op:
        for column in _CONTROL_COLUMNS:
            batch_op.add_column(column)
    with op.batch_alter_table("practice_order_intents") as batch_op:
        batch_op.add_column(
            sa.Column("dispatch_cutoff_at", sa.DateTime(timezone=True), nullable=True)
        )


def downgrade() -> None:
    with op.batch_alter_table("practice_order_intents") as batch_op:
        batch_op.drop_column("dispatch_cutoff_at")
    with op.batch_alter_table("practice_runtime_control") as batch_op:
        for column in reversed(_CONTROL_COLUMNS):
            batch_op.drop_column(column.name)
