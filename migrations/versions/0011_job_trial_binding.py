"""Bind one durable research trial to each queued job."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011_job_trial_binding"
down_revision: str | None = "0010_research_paper_persistence"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("research_trials") as batch:
        batch.add_column(sa.Column("job_id", sa.String(length=36), nullable=True))
        batch.create_foreign_key(
            "fk_research_trial_job",
            "research_jobs",
            ["job_id"],
            ["id"],
            ondelete="RESTRICT",
        )
        batch.create_unique_constraint("uq_research_trial_job", ["job_id"])


def downgrade() -> None:
    with op.batch_alter_table("research_trials") as batch:
        batch.drop_constraint("uq_research_trial_job", type_="unique")
        batch.drop_constraint("fk_research_trial_job", type_="foreignkey")
        batch.drop_column("job_id")
