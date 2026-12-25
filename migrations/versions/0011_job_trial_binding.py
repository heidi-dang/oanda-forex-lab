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
    _restore_sqlite_trial_guards()


def downgrade() -> None:
    with op.batch_alter_table("research_trials") as batch:
        batch.drop_constraint("uq_research_trial_job", type_="unique")
        batch.drop_constraint("fk_research_trial_job", type_="foreignkey")
        batch.drop_column("job_id")
    _restore_sqlite_trial_guards()


def _restore_sqlite_trial_guards() -> None:
    if op.get_bind().dialect.name != "sqlite":
        return
    op.execute(
        """
        CREATE TRIGGER trg_research_trials_update_guard
        BEFORE UPDATE ON research_trials
        WHEN OLD.id IS NOT NEW.id
          OR OLD.experiment_id IS NOT NEW.experiment_id
          OR OLD.trial_number IS NOT NEW.trial_number
          OR OLD.input_hash IS NOT NEW.input_hash
          OR OLD.created_at IS NOT NEW.created_at
        BEGIN SELECT RAISE(ABORT, 'immutable trial input'); END
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_research_trials_delete_guard
        BEFORE DELETE ON research_trials
        BEGIN SELECT RAISE(ABORT, 'research trials cannot be deleted'); END
        """
    )
