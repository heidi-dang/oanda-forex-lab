"""Bind local-paper replays to immutable research reports."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012_paper_report_binding"
down_revision: str | None = "0011_job_trial_binding"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("research_reports") as batch:
        batch.create_unique_constraint(
            "uq_research_report_scope",
            ["id", "owner_key", "execution_mode"],
        )
    if op.get_bind().dialect.name == "sqlite":
        op.execute(
            """
            CREATE TRIGGER prevent_research_reports_update
            BEFORE UPDATE ON research_reports
            BEGIN SELECT RAISE(ABORT, 'immutable evidence cannot be modified'); END
            """
        )
        op.execute(
            """
            CREATE TRIGGER prevent_research_reports_delete
            BEFORE DELETE ON research_reports
            BEGIN SELECT RAISE(ABORT, 'immutable evidence cannot be modified'); END
            """
        )
    with op.batch_alter_table("paper_portfolios") as batch:
        batch.add_column(sa.Column("research_report_id", sa.String(length=36), nullable=True))
        batch.add_column(
            sa.Column(
                "case_key",
                sa.String(length=128),
                nullable=False,
                server_default="",
            )
        )
        batch.add_column(
            sa.Column(
                "replay_event_count",
                sa.Integer(),
                nullable=False,
                server_default="0",
            )
        )
    op.execute("UPDATE paper_portfolios SET replay_event_count = last_event_seq")
    with op.batch_alter_table("paper_portfolios") as batch:
        batch.create_foreign_key(
            "fk_paper_portfolio_research_report_scope",
            "research_reports",
            ["research_report_id", "owner_key", "execution_mode"],
            ["id", "owner_key", "execution_mode"],
            ondelete="RESTRICT",
        )
        batch.create_check_constraint(
            "ck_paper_portfolio_replay_cursor",
            "replay_event_count >= last_event_seq",
        )


def downgrade() -> None:
    with op.batch_alter_table("paper_portfolios") as batch:
        batch.drop_constraint("ck_paper_portfolio_replay_cursor", type_="check")
        batch.drop_constraint(
            "fk_paper_portfolio_research_report_scope",
            type_="foreignkey",
        )
        batch.drop_column("replay_event_count")
        batch.drop_column("case_key")
        batch.drop_column("research_report_id")
    with op.batch_alter_table("research_reports") as batch:
        batch.drop_constraint("uq_research_report_scope", type_="unique")
    if op.get_bind().dialect.name == "sqlite":
        op.execute(
            """
            CREATE TRIGGER prevent_research_reports_update
            BEFORE UPDATE ON research_reports
            BEGIN SELECT RAISE(ABORT, 'immutable evidence cannot be modified'); END
            """
        )
        op.execute(
            """
            CREATE TRIGGER prevent_research_reports_delete
            BEFORE DELETE ON research_reports
            BEGIN SELECT RAISE(ABORT, 'immutable evidence cannot be modified'); END
            """
        )
