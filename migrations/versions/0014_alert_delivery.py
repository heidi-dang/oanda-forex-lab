"""Persist safety-alert monitor state and delivery attempts."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014_alert_delivery"
down_revision: str | None = "0013_paper_lifecycle_audit"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "alert_monitor_state",
        sa.Column("component", sa.String(length=48), nullable=False),
        sa.Column("observed_state", sa.String(length=24), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("last_observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "observed_state IN ('available', 'unavailable')",
            name="ck_alert_monitor_observed_state",
        ),
        sa.PrimaryKeyConstraint("component"),
    )
    op.create_table(
        "alert_events",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("component", sa.String(length=48), nullable=False),
        sa.Column("event_type", sa.String(length=32), nullable=False),
        sa.Column("delivery_state", sa.String(length=16), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_code", sa.String(length=48), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "event_type IN ('worker_unavailable', 'worker_recovered', 'delivery_test')",
            name="ck_alert_events_type",
        ),
        sa.CheckConstraint(
            "delivery_state IN ('pending', 'sending', 'delivered', 'failed')",
            name="ck_alert_events_delivery_state",
        ),
        sa.CheckConstraint("attempt_count >= 0", name="ck_alert_events_attempt_count"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key", name="uq_alert_events_idempotency_key"),
    )
    op.create_index(
        "ix_alert_events_due",
        "alert_events",
        ["delivery_state", "next_attempt_at", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_alert_events_due", table_name="alert_events")
    op.drop_table("alert_events")
    op.drop_table("alert_monitor_state")
