"""Store the one-time bootstrapped owner password hash."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015_owner_credentials"
down_revision: str | None = "0014_alert_delivery"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "owner_credentials",
        sa.Column("owner_key", sa.String(length=32), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("owner_key = 'owner'", name="ck_owner_credentials_single_owner"),
        sa.PrimaryKeyConstraint("owner_key", name="pk_owner_credentials"),
    )


def downgrade() -> None:
    op.drop_table("owner_credentials")
