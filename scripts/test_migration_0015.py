"""Verify the one-time owner credential schema."""

from __future__ import annotations

from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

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
        assert any(
            check["name"] == "ck_owner_credentials_single_owner"
            for check in checks
        )
        try:
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "INSERT INTO owner_credentials (owner_key, password_hash, created_at) "
                        "VALUES ('invalid-owner', 'not-a-password-hash', CURRENT_TIMESTAMP)"
                    )
                )
        except IntegrityError:
            pass
        else:
            raise AssertionError("owner_credentials accepted a non-owner key")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
