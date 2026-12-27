"""Verify the one-time owner credential schema."""

from __future__ import annotations

from sqlalchemy import inspect

from backend.core.config import Settings
from backend.storage.database import create_database_engine


def main() -> None:
    engine = create_database_engine(Settings())
    if engine is None:
        raise RuntimeError("DATABASE_URL is required for the owner credential migration check")
    try:
        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        assert "owner_credentials" in tables
        columns = {column["name"] for column in inspector.get_columns("owner_credentials")}
        assert {"owner_key", "password_hash", "created_at"} <= columns
        checks = inspector.get_check_constraints("owner_credentials")
        assert any("owner_key = 'owner'" in (check["sqltext"] or "") for check in checks)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
