"""Verify the alert monitor state and delivery outbox schema."""

from __future__ import annotations

from sqlalchemy import inspect

from backend.core.config import Settings
from backend.storage.database import create_database_engine


def main() -> None:
    engine = create_database_engine(Settings())
    if engine is None:
        raise RuntimeError("DATABASE_URL is required for the alert migration check")
    try:
        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        assert {"alert_monitor_state", "alert_events"} <= tables

        state_columns = {column["name"] for column in inspector.get_columns("alert_monitor_state")}
        assert {
            "component",
            "observed_state",
            "generation",
            "last_observed_at",
            "updated_at",
        } <= state_columns

        event_columns = {column["name"] for column in inspector.get_columns("alert_events")}
        assert {
            "id",
            "idempotency_key",
            "component",
            "event_type",
            "delivery_state",
            "attempt_count",
            "next_attempt_at",
            "lease_until",
            "last_attempt_at",
            "last_error_code",
            "delivered_at",
            "created_at",
            "updated_at",
        } <= event_columns
        unique_constraints = inspector.get_unique_constraints("alert_events")
        assert any(
            constraint["name"] == "uq_alert_events_idempotency_key"
            for constraint in unique_constraints
        )
        indexes = {index["name"] for index in inspector.get_indexes("alert_events")}
        assert "ix_alert_events_due" in indexes
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
