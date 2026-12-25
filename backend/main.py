"""FastAPI application for Phase 0 safe configuration and owner access."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import Engine, inspect
from sqlalchemy.exc import SQLAlchemyError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from backend.api.auth import router as auth_router
from backend.api.execution import router as execution_router
from backend.brokers.oanda_practice_orders import PracticeOrderClient
from backend.brokers.oanda_read_only import PracticeReadOnlyClient
from backend.core.config import Settings
from backend.core.status import get_readiness_status, get_system_status
from backend.execution.practice import PracticeExecutionService
from backend.execution.reductions import RiskReductionService
from backend.storage.database import create_database_engine, create_session_factory


def create_app(
    settings: Settings | None = None,
    database_engine: Engine | None = None,
) -> FastAPI:
    resolved_settings = settings or Settings()
    engine = (
        database_engine
        if database_engine is not None
        else create_database_engine(resolved_settings)
    )
    read_client = None
    if (
        resolved_settings.execution_mode == "practice"
        and resolved_settings.practice_credentials_configured
        and resolved_settings.practice_identity_configured
    ):
        read_client = PracticeReadOnlyClient(resolved_settings)
    order_client = None
    if resolved_settings.broker_order_submission_enabled:
        order_client = PracticeOrderClient(resolved_settings)
    practice_execution = PracticeExecutionService(
        resolved_settings,
        order_client=order_client,
        read_client=read_client,
        allow_sqlite_for_tests=(
            resolved_settings.app_env == "test"
            and engine is not None
            and engine.dialect.name == "sqlite"
        ),
    )
    risk_reductions = RiskReductionService(
        resolved_settings,
        practice_execution,
    )

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        if (
            engine is not None
            and resolved_settings.execution_mode == "practice"
            and resolved_settings.practice_identity_configured
        ):
            required_tables = {
                "practice_runtime_control",
                "practice_order_intents",
                "audit_events",
            }
            try:
                if required_tables.issubset(set(inspect(engine).get_table_names())):
                    factory = create_session_factory(engine)
                    if factory is not None:
                        with factory() as session:
                            practice_execution.startup_pause(session)
            except SQLAlchemyError:
                # Readiness reports DB failures; no execution path can proceed without it.
                pass
        try:
            yield
        finally:
            if read_client is not None:
                read_client.close()
            if order_client is not None:
                order_client.close()
            if engine is not None:
                engine.dispose()

    application = FastAPI(
        title="OANDA Forex Lab API",
        version="0.1.0",
        docs_url=None if resolved_settings.app_env == "production" else "/api/docs",
        redoc_url=None,
        openapi_url=(None if resolved_settings.app_env == "production" else "/api/openapi.json"),
        lifespan=lifespan,
    )

    # Pydantic/FastAPI validation details can contain submitted SecretStr input.
    # Never reflect request bodies, cookies, or user-supplied values on 422.
    @application.exception_handler(RequestValidationError)
    async def redact_request_validation(
        _request: Request, _error: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={"detail": "Invalid request payload"},
            headers={"Cache-Control": "no-store"},
        )

    application.state.settings = resolved_settings
    application.state.database_engine = engine
    application.state.session_factory = create_session_factory(engine)
    application.state.practice_execution = practice_execution
    application.state.risk_reductions = risk_reductions
    application.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=resolved_settings.allowed_hosts(),
    )

    @application.get("/api/healthz", tags=["health"])
    def health_live() -> dict[str, str]:
        return {"status": "ok"}

    @application.get("/api/v1/health/ready", tags=["health"])
    def health_ready() -> JSONResponse:
        status = get_readiness_status(resolved_settings, engine)
        return JSONResponse(
            status_code=200 if status.ready else 503,
            content=status.model_dump(mode="json", by_alias=True),
        )

    @application.get("/api/v1/system/status", tags=["system"])
    def system_status() -> dict[str, object]:
        status = get_system_status(resolved_settings, engine)
        return status.model_dump(mode="json", by_alias=True)

    application.include_router(auth_router)
    application.include_router(execution_router)
    return application


app = create_app()
