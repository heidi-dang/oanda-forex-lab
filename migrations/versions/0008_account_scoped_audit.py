"""Attach Practice audit records to their account scope."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_account_scoped_audit"
down_revision: str | None = "0007_account_identity"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("audit_events", sa.Column("account_hash", sa.String(length=64), nullable=True))
    op.create_index(
        "ix_audit_events_account_created",
        "audit_events",
        ["account_hash", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_audit_events_account_created", table_name="audit_events")
    op.drop_column("audit_events", "account_hash")
