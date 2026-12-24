"""Persist Practice-only intents, transactions, controls, and reconciliation."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_practice_execution"
down_revision: str | None = "0002_market_data"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "practice_runtime_control",
        sa.Column("id", sa.String(length=16), primary_key=True),
        sa.Column("execution_mode", sa.String(length=16), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("latch_reason", sa.String(length=64)),
        sa.Column("last_transaction_id", sa.String(length=64)),
        sa.Column("last_reconciled_at", sa.DateTime(timezone=True)),
        sa.Column("reconciliation_healthy", sa.Boolean(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("execution_mode = 'practice'", name="ck_practice_control_mode"),
        sa.CheckConstraint(
            "state IN ('paused', 'armed', 'fault')",
            name="ck_practice_control_state",
        ),
    )
    op.create_table(
        "practice_order_intents",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("dedupe_key", sa.String(length=64), nullable=False, unique=True),
        sa.Column("execution_mode", sa.String(length=16), nullable=False),
        sa.Column("account_hash", sa.String(length=64), nullable=False),
        sa.Column("instrument", sa.String(length=16), nullable=False),
        sa.Column("strategy_id", sa.String(length=64), nullable=False),
        sa.Column("strategy_version", sa.String(length=32), nullable=False),
        sa.Column("parameter_hash", sa.String(length=64), nullable=False),
        sa.Column("signal_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("signed_units", sa.Numeric(precision=24, scale=8), nullable=False),
        sa.Column("stop_loss_price", sa.Numeric(precision=24, scale=12), nullable=False),
        sa.Column("estimated_loss", sa.Numeric(precision=24, scale=12), nullable=False),
        sa.Column("estimated_notional", sa.Numeric(precision=24, scale=12), nullable=False),
        sa.Column("estimated_margin", sa.Numeric(precision=24, scale=12), nullable=False),
        sa.Column("risk_policy_hash", sa.String(length=64), nullable=False),
        sa.Column("state", sa.String(length=24), nullable=False),
        sa.Column("client_extension_id", sa.String(length=32), nullable=False, unique=True),
        sa.Column("broker_order_id", sa.String(length=64)),
        sa.Column("broker_trade_id", sa.String(length=64)),
        sa.Column("broker_request_id", sa.String(length=64)),
        sa.Column("last_transaction_id", sa.String(length=64)),
        sa.Column("request_json", sa.Text(), nullable=False),
        sa.Column("error_code", sa.String(length=64)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("execution_mode = 'practice'", name="ck_practice_intent_mode"),
        sa.CheckConstraint(
            "state IN ('created', 'blocked', 'reserved', 'submitting', 'acknowledged', "
            "'unknown', 'rejected', 'working', 'part_filled', 'filled', 'cancelled', 'expired')",
            name="ck_practice_intent_state",
        ),
    )
    op.create_index(
        "ix_practice_intents_account_hash",
        "practice_order_intents",
        ["account_hash"],
    )
    op.create_index(
        "ix_practice_intents_state_created",
        "practice_order_intents",
        ["state", "created_at"],
    )
    op.create_table(
        "practice_broker_transactions",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("execution_mode", sa.String(length=16), nullable=False),
        sa.Column("account_hash", sa.String(length=64), nullable=False),
        sa.Column("transaction_id", sa.String(length=64), nullable=False),
        sa.Column("transaction_type", sa.String(length=48), nullable=False),
        sa.Column("order_id", sa.String(length=64)),
        sa.Column("intent_id", sa.String(length=36)),
        sa.Column("broker_time", sa.DateTime(timezone=True)),
        sa.Column("event_json", sa.Text(), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("execution_mode = 'practice'", name="ck_practice_transaction_mode"),
        sa.ForeignKeyConstraint(
            ["intent_id"],
            ["practice_order_intents.id"],
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "account_hash",
            "transaction_id",
            name="uq_practice_transaction_account_id",
        ),
    )
    op.create_index(
        "ix_practice_transactions_intent",
        "practice_broker_transactions",
        ["intent_id", "received_at"],
    )
    op.create_table(
        "practice_trade_projections",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("execution_mode", sa.String(length=16), nullable=False),
        sa.Column("account_hash", sa.String(length=64), nullable=False),
        sa.Column("broker_trade_id", sa.String(length=64), nullable=False),
        sa.Column("stop_loss_order_id", sa.String(length=64)),
        sa.Column("intent_id", sa.String(length=36)),
        sa.Column("instrument", sa.String(length=16), nullable=False),
        sa.Column("signed_units", sa.Numeric(precision=24, scale=8), nullable=False),
        sa.Column("entry_price", sa.Numeric(precision=24, scale=12), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("execution_mode = 'practice'", name="ck_practice_trade_mode"),
        sa.CheckConstraint(
            "state IN ('open', 'closed', 'reduced')",
            name="ck_practice_trade_state",
        ),
        sa.ForeignKeyConstraint(
            ["intent_id"],
            ["practice_order_intents.id"],
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "account_hash",
            "broker_trade_id",
            name="uq_practice_trade_account_id",
        ),
    )
    op.create_index(
        "ix_practice_trade_account_state",
        "practice_trade_projections",
        ["account_hash", "state"],
    )
    op.create_table(
        "practice_reconciliation_records",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("execution_mode", sa.String(length=16), nullable=False),
        sa.Column("account_hash", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("last_transaction_id", sa.String(length=64), nullable=False),
        sa.Column("snapshot_hash", sa.String(length=64), nullable=False),
        sa.Column("discrepancy_codes_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "execution_mode = 'practice'",
            name="ck_practice_reconciliation_mode",
        ),
        sa.CheckConstraint(
            "status IN ('clean', 'drift', 'failed')",
            name="ck_practice_reconciliation_status",
        ),
    )
    op.create_index(
        "ix_practice_reconciliation_account_time",
        "practice_reconciliation_records",
        ["account_hash", "created_at"],
    )
    op.create_table(
        "audit_events",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("actor", sa.String(length=24), nullable=False),
        sa.Column("event_type", sa.String(length=48), nullable=False),
        sa.Column("request_id", sa.String(length=36), nullable=False),
        sa.Column("context_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_audit_events_created_at", "audit_events", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_audit_events_created_at", table_name="audit_events")
    op.drop_table("audit_events")
    op.drop_index(
        "ix_practice_reconciliation_account_time",
        table_name="practice_reconciliation_records",
    )
    op.drop_table("practice_reconciliation_records")
    op.drop_index("ix_practice_trade_account_state", table_name="practice_trade_projections")
    op.drop_table("practice_trade_projections")
    op.drop_index("ix_practice_transactions_intent", table_name="practice_broker_transactions")
    op.drop_table("practice_broker_transactions")
    op.drop_index("ix_practice_intents_state_created", table_name="practice_order_intents")
    op.drop_index("ix_practice_intents_account_hash", table_name="practice_order_intents")
    op.drop_table("practice_order_intents")
    op.drop_table("practice_runtime_control")
