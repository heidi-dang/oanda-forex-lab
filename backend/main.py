"""FastAPI application for Phase 0 safe configuration and owner access."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from threading import Event, Thread
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import Engine, inspect
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from backend.api.auth import router as auth_router
from backend.api.catalog import router as catalog_router
from backend.api.execution import router as execution_router
from backend.api.history import router as history_router
from backend.api.paper import router as paper_router
from backend.api.research import router as research_router
from backend.backtesting.worker import run_worker
from backend.brokers.oanda_practice_orders import PracticeOrderClient
from backend.brokers.oanda_read_only import PracticeReadOnlyClient
from backend.core.config import Settings
from backend.core.http_middleware import RequestContextMiddleware
from backend.core.status import get_readiness_status, get_system_status
from backend.execution.practice import PracticeExecutionService
from backend.execution.reductions import RiskReductionService
from backend.paper.service import recover_running_paper_portfolios
from backend.paper.worker import run_paper_worker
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
        application.state.research_worker_ready = False
        application.state.paper_worker_ready = False
        research_shutdown = Event()
        research_thread: Thread | None = None
        paper_shutdown = Event()
        paper_thread: Thread | None = None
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
        if (
            engine is not None
            and engine.dialect.name == "postgresql"
            and resolved_settings.app_env == "development"
        ):
            required_research_tables = {
                "research_jobs",
                "research_experiments",
                "research_trials",
                "research_reports",
                "dataset_manifests",
                "dataset_candles",
                "strategy_versions",
                "risk_policy_versions",
            }
            required_paper_tables = {
                "paper_portfolios",
                "paper_ledger_events",
                "paper_position_lots",
                "paper_equity_snapshots",
                "paper_risk_decisions",
                "paper_audit_events",
            }
            try:
                available_tables = set(inspect(engine).get_table_names())
                inspector = inspect(engine)
                research_trial_columns = (
                    {column["name"] for column in inspector.get_columns("research_trials")}
                    if "research_trials" in available_tables
                    else set()
                )
                paper_portfolio_columns = (
                    {column["name"] for column in inspector.get_columns("paper_portfolios")}
                    if "paper_portfolios" in available_tables
                    else set()
                )
                if (
                    required_research_tables.issubset(available_tables)
                    and "job_id" in research_trial_columns
                ):
                    factory = create_session_factory(engine)
                    if factory is not None:
                        research_thread = Thread(
                            target=run_worker,
                            kwargs={
                                "sessions": factory,
                                "worker": f"research-{uuid4().hex}",
                                "shutdown": research_shutdown,
                            },
                            name="local-research-worker",
                            daemon=True,
                        )
                        research_thread.start()
                        application.state.research_worker_ready = True
                        if required_paper_tables.issubset(available_tables) and {
                            "research_report_id",
                            "case_key",
                            "replay_event_count",
                        }.issubset(paper_portfolio_columns):
                            with factory() as db:
                                recover_running_paper_portfolios(db)
                            paper_thread = Thread(
                                target=run_paper_worker,
                                kwargs={"sessions": factory, "shutdown": paper_shutdown},
                                name="local-paper-replay-worker",
                                daemon=True,
                            )
                            paper_thread.start()
                            application.state.paper_worker_ready = True
            except SQLAlchemyError:
                # Job creation remains unavailable if worker prerequisites fail.
                pass
        try:
            yield
        finally:
            research_shutdown.set()
            paper_shutdown.set()
            if research_thread is not None:
                research_thread.join(timeout=20)
            if paper_thread is not None:
                paper_thread.join(timeout=20)
            application.state.research_worker_ready = False
            application.state.paper_worker_ready = False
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
    def error_response(request: Request, status_code: int) -> JSONResponse:
        error_details = {
            400: ("bad_request", "Request could not be accepted"),
            401: ("unauthorized", "Authentication is required or has expired"),
            403: ("forbidden", "Request could not be verified"),
            404: ("not_found", "Requested resource was not found"),
            405: ("method_not_allowed", "Request method is not allowed"),
            409: ("conflict", "Request conflicts with current state"),
            413: ("request_too_large", "Request body exceeds the configured limit"),
            422: ("invalid_request", "Invalid request payload"),
            429: ("rate_limited", "Too many requests"),
            503: ("service_unavailable", "The service is not available"),
        }
        code, message = error_details.get(
            status_code, ("request_rejected", "Request could not be completed")
        )
        request_id = getattr(request.state, "request_id", "unavailable")
        return JSONResponse(
            status_code=status_code,
            content={"code": code, "message": message, "requestId": request_id},
            headers={"Cache-Control": "no-store"},
        )

    @application.exception_handler(RequestValidationError)
    async def redact_request_validation(
        request: Request, _error: RequestValidationError
    ) -> JSONResponse:
        return error_response(request, 422)

    @application.exception_handler(StarletteHTTPException)
    async def redact_http_error(request: Request, error: StarletteHTTPException) -> JSONResponse:
        return error_response(request, error.status_code)

    application.state.settings = resolved_settings
    application.state.database_engine = engine
    application.state.session_factory = create_session_factory(engine)
    application.state.practice_execution = practice_execution
    application.state.risk_reductions = risk_reductions
    application.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=resolved_settings.allowed_hosts(),
    )
    # Added after TrustedHostMiddleware so it remains the outer request layer:
    # even rejected Host headers receive a correlation ID and bounded-body checks.
    application.add_middleware(RequestContextMiddleware)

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
    application.include_router(catalog_router)
    application.include_router(execution_router)
    application.include_router(history_router)
    application.include_router(research_router)
    application.include_router(paper_router)
    return application


app = create_app()
