"""Database connection helpers. Connections are created only when configured."""

from __future__ import annotations

from collections.abc import Generator

from fastapi import HTTPException, Request
from pydantic import SecretStr
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from backend.core.config import Settings


def normalize_database_url(value: str) -> str:
    if value.startswith("postgres://"):
        return value.replace("postgres://", "postgresql+psycopg://", 1)
    if value.startswith("postgresql://"):
        return value.replace("postgresql://", "postgresql+psycopg://", 1)
    return value


def create_database_engine(settings: Settings) -> Engine | None:
    if settings.database_url is None:
        return None
    return create_database_engine_from_url(settings.database_url)


def create_database_engine_from_url(database_url_secret: SecretStr) -> Engine:
    """Create an engine from a secret URL without loading unrelated app settings."""
    database_url = normalize_database_url(database_url_secret.get_secret_value())
    engine_options: dict[str, object] = {
        "pool_pre_ping": True,
        "hide_parameters": True,
    }
    if database_url.startswith("postgresql+psycopg://"):
        engine_options.update(
            pool_timeout=5,
            connect_args={
                "connect_timeout": 5,
                "options": "-c statement_timeout=15000 -c lock_timeout=5000",
            },
        )
    return create_engine(
        database_url,
        **engine_options,
    )


def create_session_factory(engine: Engine | None) -> sessionmaker[Session] | None:
    if engine is None:
        return None
    return sessionmaker(bind=engine, expire_on_commit=False)


def get_db_session(request: Request) -> Generator[Session, None, None]:
    factory: sessionmaker[Session] | None = request.app.state.session_factory
    if factory is None:
        raise HTTPException(status_code=503, detail="Service is not configured")
    session = factory()
    try:
        yield session
    finally:
        session.close()


def dispose_database(request: Request) -> None:
    engine: Engine | None = request.app.state.database_engine
    if engine is not None:
        engine.dispose()
