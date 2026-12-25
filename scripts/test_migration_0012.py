"""Verify the S6 paper-report binding migration on a disposable database."""

from __future__ import annotations

from sqlalchemy import inspect

from backend.core.config import Settings
from backend.storage.database import create_database_engine


def main() -> None:
    engine = create_database_engine(Settings())
    if engine is None:
        raise RuntimeError("DATABASE_URL is required for the migration check")
    try:
        inspector = inspect(engine)
        trial_columns = {column["name"] for column in inspector.get_columns("research_trials")}
        paper_columns = {column["name"] for column in inspector.get_columns("paper_portfolios")}
        assert "job_id" in trial_columns
        assert {
            "research_report_id",
            "case_key",
            "replay_event_count",
        } <= paper_columns
        report_scope = {
            tuple(constraint["column_names"])
            for constraint in inspector.get_unique_constraints("research_reports")
        }
        assert ("id", "owner_key", "execution_mode") in report_scope
        paper_foreign_keys = inspector.get_foreign_keys("paper_portfolios")
        assert any(
            constraint["constrained_columns"]
            == ["research_report_id", "owner_key", "execution_mode"]
            and constraint["referred_table"] == "research_reports"
            and constraint["referred_columns"] == ["id", "owner_key", "execution_mode"]
            for constraint in paper_foreign_keys
        )
        if engine.dialect.name == "sqlite":
            with engine.connect() as connection:
                triggers: set[str] = set(
                    connection.exec_driver_sql(
                        "SELECT name FROM sqlite_master WHERE type = 'trigger'"
                    ).scalars()
                )
            assert {
                "prevent_research_reports_update",
                "prevent_research_reports_delete",
                "trg_research_trials_update_guard",
                "trg_research_trials_delete_guard",
            } <= triggers
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
