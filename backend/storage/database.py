"""Database connection helpers. Connections are created only when configured."""

from __future__ import annotations

from collections.abc import Generator

from fastapi import HTTPException, Request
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
    return create_engine(
        normalize_database_url(settings.database_url.get_secret_value()),
        pool_pre_ping=True,
        hide_parameters=True,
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
