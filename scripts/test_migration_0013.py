"""Verify scoped, immutable local-paper lifecycle audit storage."""

from __future__ import annotations

from sqlalchemy import inspect

from backend.core.config import Settings
from backend.storage.database import create_database_engine


def main() -> None:
    engine = create_database_engine(Settings())
    if engine is None:
        raise RuntimeError("DATABASE_URL is required for the audit migration check")
    try:
        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        assert "paper_audit_events" in tables
        columns = {column["name"] for column in inspector.get_columns("paper_audit_events")}
        assert {
            "id",
            "portfolio_id",
            "owner_key",
            "execution_mode",
            "generation",
            "event_type",
            "request_id",
            "created_at",
        } <= columns
        foreign_keys = inspector.get_foreign_keys("paper_audit_events")
        assert any(
            item["constrained_columns"] == ["portfolio_id", "owner_key", "execution_mode"]
            and item["referred_table"] == "paper_portfolios"
            and item["referred_columns"] == ["id", "owner_key", "execution_mode"]
            for item in foreign_keys
        )
        if engine.dialect.name == "sqlite":
            with engine.connect() as connection:
                triggers: set[str] = set(
                    connection.exec_driver_sql(
                        "SELECT name FROM sqlite_master WHERE type = 'trigger'"
                    ).scalars()
                )
            assert {
                "prevent_paper_audit_events_update",
                "prevent_paper_audit_events_delete",
            } <= triggers
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
