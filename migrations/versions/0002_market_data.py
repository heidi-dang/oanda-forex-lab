"""Store validated market candles and dataset manifests."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_market_data"
down_revision: str | None = "0001_owner_sessions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "market_candles",
        sa.Column("instrument", sa.String(length=16), primary_key=True),
        sa.Column("granularity", sa.String(length=8), primary_key=True),
        sa.Column("candle_time", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("source", sa.String(length=32), primary_key=True),
        sa.Column("alignment_timezone", sa.String(length=64), primary_key=True),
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
        sa.Column("dataset_hash", sa.String(length=64), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_market_candles_series_time",
        "market_candles",
        ["instrument", "granularity", "candle_time"],
    )
    op.create_table(
        "dataset_manifests",
        sa.Column("dataset_hash", sa.String(length=64), primary_key=True),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("instrument", sa.String(length=16), nullable=False),
        sa.Column("granularity", sa.String(length=8), nullable=False),
        sa.Column("candle_count", sa.Integer(), nullable=False),
        sa.Column("start_time", sa.DateTime(timezone=True)),
        sa.Column("end_time", sa.DateTime(timezone=True)),
        sa.Column("price_components", sa.String(length=3), nullable=False),
        sa.Column("alignment_timezone", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("dataset_manifests")
    op.drop_index("ix_market_candles_series_time", table_name="market_candles")
    op.drop_table("market_candles")
