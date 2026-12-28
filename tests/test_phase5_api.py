from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from argon2 import PasswordHasher
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from backend.api.auth import SESSION_COOKIE
from backend.api.pagination import decode_page_cursor, encode_page_cursor
from backend.core.config import Settings
from backend.core.identity import stable_account_hash
from backend.main import create_app
from backend.storage.models import (
    Base,
    DatasetManifestRecord,
    PracticeBrokerTransaction,
    PracticeOrderIntent,
    PracticeReconciliationRecord,
    PracticeTradeProjection,
    RiskPolicyVersionRecord,
    StrategyVersionRecord,
)


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        app_env="test",
        app_public_origin="https://lab.example",
        session_secret="s" * 32,
        owner_password_hash=PasswordHasher().hash("synthetic-catalog-owner"),
        database_url="sqlite:///unused-by-injected-engine",
    )


def test_catalog_reads_require_auth_and_scope_versions_to_owner(tmp_path: Any) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'catalog.db'}")
    Base.metadata.create_all(engine)
    now = datetime(2026, 12, 25, tzinfo=UTC)
    with Session(engine) as session:
        session.add_all(
            [
                DatasetManifestRecord(
                    dataset_hash="a" * 64,
                    source="synthetic_fixture",
                    instrument="EUR_USD",
                    granularity="H1",
                    candle_count=120,
                    start_time=now,
                    end_time=now,
                    price_components="MBA",
                    alignment_timezone="UTC",
                    quality_status="validated",
                    quality_flags_json=json.dumps(["synthetic"]),
                    calendar_version="calendar-test-v1",
                    calendar_definition_json="{}",
                    created_at=now,
                ),
                DatasetManifestRecord(
                    dataset_hash="b" * 64,
                    source="synthetic_fixture",
                    instrument="EUR_USD",
                    granularity="H1",
                    candle_count=120,
                    start_time=now,
                    end_time=now,
                    price_components="MBA",
                    alignment_timezone="UTC",
                    quality_status="validated",
                    quality_flags_json=json.dumps(["synthetic"]),
                    calendar_version="calendar-test-v1",
                    calendar_definition_json="{}",
                    created_at=now,
                ),
            ]
        )
        session.add_all(
            [
                StrategyVersionRecord(
                    id="strategy-owner-approved",
                    owner_key="owner",
                    strategy_id="ema_cross",
                    semantic_version="1.0.0",
                    parameters_json=json.dumps({"fast": 8, "slow": 21}),
                    content_hash="1" * 64,
                    approved=True,
                    created_at=now,
                ),
                StrategyVersionRecord(
                    id="strategy-other-owner",
                    owner_key="other-owner",
                    strategy_id="secret_strategy",
                    semantic_version="1.0.0",
                    parameters_json=json.dumps({"period": 99}),
                    content_hash="2" * 64,
                    approved=True,
                    created_at=now,
                ),
                StrategyVersionRecord(
                    id="strategy-owner-unapproved",
                    owner_key="owner",
                    strategy_id="draft_strategy",
                    semantic_version="0.1.0",
                    parameters_json=json.dumps({"period": 5}),
                    content_hash="3" * 64,
                    approved=False,
                    created_at=now,
                ),
                RiskPolicyVersionRecord(
                    id="policy-owner-approved",
                    owner_key="owner",
                    policy_id="conservative",
                    semantic_version="1.0.0",
                    policy_json=json.dumps({"maxRisk": "0.0025"}),
                    content_hash="4" * 64,
                    approved=True,
                    created_at=now,
                ),
                RiskPolicyVersionRecord(
                    id="policy-other-owner",
                    owner_key="other-owner",
                    policy_id="private_policy",
                    semantic_version="1.0.0",
                    policy_json=json.dumps({"maxRisk": "0.9"}),
                    content_hash="5" * 64,
                    approved=True,
                    created_at=now,
                ),
            ]
        )
        session.commit()

    app = create_app(_settings(), database_engine=engine)
    try:
        with TestClient(app, base_url="https://lab.example") as client:
            unauthenticated = client.get("/api/v1/datasets")
            unauthenticated_preflight = client.post(
                "/api/v1/engine/strategy-orders/preflight",
                json={
                    "strategyVersionId": "strategy-owner-approved",
                    "riskPolicyVersionId": "policy-owner-approved",
                    "instrument": "EUR_USD",
                },
            )
            assert unauthenticated.status_code == 401
            assert unauthenticated_preflight.status_code == 401
            assert unauthenticated.json()["code"] == "unauthorized"
            login = client.post(
                "/api/v1/auth/login",
                headers={"Origin": "https://lab.example"},
                json={"password": "synthetic-catalog-owner"},
            )
            assert login.status_code == 200
            assert client.cookies.get(SESSION_COOKIE)
            csrf = login.json()["csrfToken"]

            datasets = client.get("/api/v1/datasets?limit=1")
            dataset_page_two = client.get(
                f"/api/v1/datasets?limit=1&cursor={datasets.json()['nextCursor']}"
            )
            tampered_cursor = client.get("/api/v1/datasets?cursor=invalid")
            dataset = client.get(f"/api/v1/datasets/{'a' * 64}")
            strategies = client.get("/api/v1/strategies")
            policies = client.get("/api/v1/risk-policies")
            oversized = client.get("/api/v1/strategies?limit=101")
            preflight = client.post(
                "/api/v1/engine/strategy-orders/preflight",
                headers={"Origin": "https://lab.example", "X-CSRF-Token": csrf},
                json={
                    "strategyVersionId": "strategy-owner-approved",
                    "riskPolicyVersionId": "policy-owner-approved",
                    "instrument": "EUR_USD",
                },
            )
            owner_mismatch = client.post(
                "/api/v1/engine/strategy-orders/preflight",
                headers={"Origin": "https://lab.example", "X-CSRF-Token": csrf},
                json={
                    "strategyVersionId": "strategy-other-owner",
                    "riskPolicyVersionId": "policy-owner-approved",
                    "instrument": "EUR_USD",
                },
            )

        assert datasets.status_code == 200
        assert datasets.json()["mode"] == "simulation"
        assert datasets.json()["source"] == "dataset_registry"
        assert datasets.json()["items"][0]["qualityFlags"] == ["synthetic"]
        assert datasets.json()["items"][0]["datasetHash"] == "b" * 64
        assert datasets.json()["nextCursor"]
        assert dataset_page_two.status_code == 200
        assert dataset_page_two.json()["items"][0]["datasetHash"] == "a" * 64
        assert dataset_page_two.json()["nextCursor"] is None
        assert tampered_cursor.status_code == 422
        assert datasets.headers["x-request-id"]
        assert dataset.status_code == 200
        assert "candles" not in dataset.json()
        assert strategies.status_code == 200
        assert [item["id"] for item in strategies.json()["items"]] == ["strategy-owner-approved"]
        assert strategies.json()["items"][0]["parameters"] == {"fast": 8, "slow": 21}
        assert policies.status_code == 200
        assert [item["id"] for item in policies.json()["items"]] == ["policy-owner-approved"]
        assert preflight.status_code == 200
        assert preflight.json()["status"] == "blocked"
        assert preflight.json()["intentCreated"] is False
        assert preflight.json()["intentId"] is None
        assert preflight.json()["orderSubmissionEnabled"] is False
        assert {
            "G1_NOT_ACCEPTED",
            "G2_NOT_ACCEPTED",
            "AUTHORITATIVE_RISK_SNAPSHOT_PROVIDER_UNAVAILABLE",
            "STRATEGY_SIGNAL_PROVIDER_UNAVAILABLE",
            "PRACTICE_DISPATCH_PATH_DISABLED",
            "PRACTICE_MODE_REQUIRED",
        } == set(preflight.json()["blockers"])
        assert owner_mismatch.status_code == 404
        assert oversized.status_code == 422
        with Session(engine) as session:
            assert session.scalar(select(func.count()).select_from(PracticeOrderIntent)) == 0
        assert oversized.json()["code"] == "invalid_request"
        assert oversized.headers["x-request-id"] == oversized.json()["requestId"]
    finally:
        engine.dispose()


def test_practice_history_is_account_scoped_bounded_and_sanitized(tmp_path: Any) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'practice-history.db'}")
    Base.metadata.create_all(engine)
    now = datetime(2026, 12, 25, tzinfo=UTC)
    account_id = "111-222-3333333-444"
    account_key = "synthetic-stable-account-hash-key"
    account_hash = stable_account_hash(account_id, account_key)
    other_hash = stable_account_hash("999-888-7777777-666", account_key)

    def intent(
        *,
        id: str,
        scoped_hash: str,
        state: str,
    ) -> PracticeOrderIntent:
        return PracticeOrderIntent(
            id=id,
            dedupe_key=f"dedupe-{id}",
            execution_mode="practice",
            account_hash=scoped_hash,
            instrument="EUR_USD",
            strategy_id="ema_cross",
            strategy_version="1.0.0",
            parameter_hash="a" * 64,
            signal_time=now,
            signed_units=Decimal("1000"),
            stop_loss_price=Decimal("1.0100"),
            estimated_loss=Decimal("25"),
            estimated_notional=Decimal("1050"),
            estimated_margin=Decimal("35"),
            risk_policy_hash="b" * 64,
            state=state,
            client_extension_id=f"client-{id}",
            risk_snapshot_id=None,
            risk_decision_hash="c" * 64,
            risk_evaluation_json='{"must_not_be_returned":"private-context"}',
            request_json='{"instrument":"EUR_USD"}',
            error_code=None,
            created_at=now,
            updated_at=now,
        )

    with Session(engine) as session:
        session.add_all(
            [
                intent(id="intent-scoped", scoped_hash=account_hash, state="blocked"),
                intent(id="intent-other-account", scoped_hash=other_hash, state="filled"),
                PracticeTradeProjection(
                    id="projection-scoped",
                    execution_mode="practice",
                    account_hash=account_hash,
                    broker_trade_id="trade-scoped",
                    intent_id="intent-scoped",
                    instrument="EUR_USD",
                    signed_units=Decimal("1000"),
                    entry_price=Decimal("1.0500"),
                    state="open",
                    updated_at=now,
                ),
                PracticeTradeProjection(
                    id="projection-other-account",
                    execution_mode="practice",
                    account_hash=other_hash,
                    broker_trade_id="trade-other",
                    intent_id="intent-other-account",
                    instrument="EUR_USD",
                    signed_units=Decimal("9999"),
                    entry_price=Decimal("9.9999"),
                    state="open",
                    updated_at=now,
                ),
                PracticeBrokerTransaction(
                    id="transaction-scoped",
                    execution_mode="practice",
                    account_hash=account_hash,
                    transaction_id="1001",
                    transaction_type="ORDER_FILL",
                    order_id="order-scoped",
                    intent_id="intent-scoped",
                    broker_time=now,
                    event_json=json.dumps(
                        {
                            "id": "1001",
                            "type": "ORDER_FILL",
                            "accountID": "SYNTHETIC-PRIVATE-ACCOUNT-DO-NOT-RETURN",
                            "orderID": "order-scoped",
                            "tradeID": "trade-scoped",
                            "time": "2026-12-25T00:00:00Z",
                            "instrument": "EUR_USD",
                            "units": "1000",
                            "price": "1.05",
                            "pl": "1.2",
                            "commission": "0.1",
                            "financing": "0",
                        }
                    ),
                    received_at=now,
                ),
                PracticeReconciliationRecord(
                    id="reconciliation-scoped",
                    execution_mode="practice",
                    account_hash=account_hash,
                    status="clean",
                    last_transaction_id="1001",
                    snapshot_hash="d" * 64,
                    discrepancy_codes_json='["synthetic_fixture"]',
                    created_at=now,
                ),
            ]
        )
        session.commit()

    settings = Settings(
        _env_file=None,
        app_env="test",
        app_public_origin="https://lab.example",
        execution_mode="practice",
        broker_order_submission_enabled=False,
        oanda_practice_account_id=account_id,
        practice_account_hash_key=account_key,
        session_secret="s" * 32,
        owner_password_hash=PasswordHasher().hash("synthetic-catalog-owner"),
        database_url="sqlite:///unused-by-injected-engine",
    )
    app = create_app(settings, database_engine=engine)
    try:
        with TestClient(app, base_url="https://lab.example") as client:
            unauthorized = client.get("/api/v1/engine/orders")
            login = client.post(
                "/api/v1/auth/login",
                headers={"Origin": "https://lab.example"},
                json={"password": "synthetic-catalog-owner"},
            )
            orders = client.get("/api/v1/engine/orders?limit=1")
            fills = client.get("/api/v1/engine/fills")
            trades = client.get("/api/v1/engine/trades")
            positions = client.get("/api/v1/engine/positions")
            decisions = client.get("/api/v1/engine/decisions")
            reconciliations = client.get("/api/v1/engine/reconciliations")

        assert unauthorized.status_code == 401
        assert login.status_code == 200
        assert orders.status_code == 200
        assert [item["id"] for item in orders.json()["items"]] == ["intent-scoped"]
        assert orders.json()["source"] == "practice"
        assert fills.status_code == 200
        assert fills.json()["items"][0]["price"] == "1.05"
        assert trades.status_code == 200
        assert [item["id"] for item in trades.json()["items"]] == ["trade-scoped"]
        assert positions.status_code == 200
        assert [item["id"] for item in positions.json()["items"]] == ["trade-scoped"]
        assert decisions.status_code == 200
        assert decisions.json()["items"][0]["decision"] == "blocked"
        assert "private-context" not in decisions.text
        assert reconciliations.status_code == 200
        assert reconciliations.json()["items"][0]["discrepancyCodes"] == ["synthetic_fixture"]
        assert "SYNTHETIC-PRIVATE-ACCOUNT-DO-NOT-RETURN" not in fills.text
        assert "trade-other" not in trades.text
        assert orders.json()["nextCursor"] is None
    finally:
        engine.dispose()


def test_research_and_paper_routes_require_valid_owner_scoped_sources(tmp_path: Any) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'worker-contracts.db'}")
    Base.metadata.create_all(engine)
    settings = _settings()
    app = create_app(settings, database_engine=engine)
    try:
        with TestClient(app, base_url="https://lab.example") as client:
            unauthenticated = client.get("/api/v1/research/jobs")
            login = client.post(
                "/api/v1/auth/login",
                headers={"Origin": "https://lab.example"},
                json={"password": "synthetic-catalog-owner"},
            )
            csrf = login.json()["csrfToken"]
            unavailable_jobs = client.get("/api/v1/research/jobs")
            invalid_mutation = client.post(
                "/api/v1/research/jobs",
                headers={"Origin": "https://lab.example", "Idempotency-Key": "synthetic-job"},
                json={
                    "datasetHash": "a" * 64,
                    "strategyVersionId": "strategy-v1",
                    "riskPolicyVersionId": "policy-v1",
                    "startingBalance": "10000",
                    "gapStressPriceBuffer": "0.0005",
                    "instrumentSpec": {
                        "name": "EUR_USD",
                        "type": "CURRENCY",
                        "displayName": "EUR/USD",
                        "pipLocation": -4,
                        "displayPrecision": 5,
                        "tradeUnitsPrecision": 0,
                        "minimumTradeSize": "1",
                        "marginRate": "0.05",
                    },
                    "simulationCosts": {
                        "account_currency": "USD",
                        "quote_to_account_rate": "1",
                        "commission_per_unit": "0.00005",
                        "slippage_price": "0.00001",
                        "financing_per_unit_per_bar": "0.0000001",
                        "assumption_label": "Synthetic test-only assumptions.",
                    },
                },
            )
            unavailable_job_create = client.post(
                "/api/v1/research/jobs",
                headers={
                    "Origin": "https://lab.example",
                    "X-CSRF-Token": csrf,
                    "Idempotency-Key": "synthetic-job",
                },
                json={
                    "datasetHash": "a" * 64,
                    "strategyVersionId": "strategy-v1",
                    "riskPolicyVersionId": "policy-v1",
                    "startingBalance": "10000",
                    "gapStressPriceBuffer": "0.0005",
                    "instrumentSpec": {
                        "name": "EUR_USD",
                        "type": "CURRENCY",
                        "displayName": "EUR/USD",
                        "pipLocation": -4,
                        "displayPrecision": 5,
                        "tradeUnitsPrecision": 0,
                        "minimumTradeSize": "1",
                        "marginRate": "0.05",
                    },
                    "simulationCosts": {
                        "account_currency": "USD",
                        "quote_to_account_rate": "1",
                        "commission_per_unit": "0.00005",
                        "slippage_price": "0.00001",
                        "financing_per_unit_per_bar": "0.0000001",
                        "assumption_label": "Synthetic test-only assumptions.",
                    },
                },
            )
            unavailable_report = client.get("/api/v1/research/reports/not-ready")
            unavailable_paper_create = client.post(
                "/api/v1/paper/portfolios",
                headers={"Origin": "https://lab.example", "X-CSRF-Token": csrf},
                json={
                    "name": "Synthetic paper",
                    "reportId": "not-ready",
                    "windowName": "validation",
                    "scenarioName": "base",
                },
            )

        assert unauthenticated.status_code == 401
        assert login.status_code == 200
        assert unavailable_jobs.status_code == 200
        assert unavailable_jobs.json()["items"] == []
        assert unavailable_jobs.json()["nextCursor"] is None
        assert invalid_mutation.status_code == 403
        assert unavailable_job_create.status_code == 404
        assert unavailable_report.status_code == 404
        assert unavailable_paper_create.status_code == 404
        assert "synthetic-job" not in unavailable_job_create.text
    finally:
        engine.dispose()


def test_page_cursors_are_bound_to_scope_resource_and_filters() -> None:
    settings = _settings()
    timestamp = datetime(2026, 12, 25, tzinfo=UTC)
    filters = {"state": "blocked"}
    cursor = encode_page_cursor(
        settings=settings,
        scope="owner-scope-one",
        resource="practice-orders",
        filters=filters,
        timestamp=timestamp,
        item_id="intent-1",
    )

    position = decode_page_cursor(
        cursor,
        settings=settings,
        scope="owner-scope-one",
        resource="practice-orders",
        filters=filters,
    )
    assert position is not None
    assert position.timestamp == timestamp
    assert position.item_id == "intent-1"

    with pytest.raises(HTTPException) as wrong_scope:
        decode_page_cursor(
            cursor,
            settings=settings,
            scope="owner-scope-two",
            resource="practice-orders",
            filters=filters,
        )
    with pytest.raises(HTTPException) as wrong_filter:
        decode_page_cursor(
            cursor,
            settings=settings,
            scope="owner-scope-one",
            resource="practice-orders",
            filters={"state": "filled"},
        )
    assert wrong_scope.value.status_code == 422
    assert wrong_filter.value.status_code == 422
