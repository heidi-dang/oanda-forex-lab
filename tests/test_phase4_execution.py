from __future__ import annotations

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from threading import Event
from typing import Any, cast

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from backend.api.auth import SESSION_COOKIE
from backend.brokers.oanda_practice_orders import (
    MarketOrderInstruction,
    PracticeOrderClient,
    PracticeOrderError,
    PracticeOrderRejected,
    PracticeOrderResponse,
    PracticeSubmissionUncertain,
)
from backend.brokers.oanda_read_only import (
    PracticeAccountState,
    PracticeAPIError,
    PracticeOpenOrder,
    PracticeReadOnlyClient,
)
from backend.brokers.oanda_schemas import PracticeTransactionsPage
from backend.core.config import Settings
from backend.core.identity import practice_control_id, stable_account_hash
from backend.domain.instruments import InstrumentSpec
from backend.domain.signals import Signal
from backend.execution.practice import (
    PracticeExecutionService,
    _adverse_price_bound,
    _ExecutorLock,
    _maximum_exposure_price,
)
from backend.execution.state import (
    IntentState,
    InvalidIntentTransition,
    transition_state,
)
from backend.main import create_app
from backend.risk.context import (
    RiskSnapshotSource,
    build_authoritative_practice_context,
    risk_context_binding_hash,
)
from backend.risk.engine import RiskContext, RiskEngine, RiskPolicy
from backend.storage.models import (
    AuditEvent,
    AuthSession,
    Base,
    PracticeBrokerTransaction,
    PracticeOrderIntent,
    PracticeReconciliationRecord,
    PracticeRiskReductionIntent,
    PracticeRiskSnapshotRecord,
    PracticeRuntimeControl,
    PracticeTradeProjection,
)

FAKE_TOKEN = "synthetic-phase4-token"
FAKE_ACCOUNT_ID = "111-222-3333333-444"
SESSION_KEY = "synthetic-session-secret-for-phase4-tests"
ACCOUNT_HASH_KEY = "synthetic-stable-account-hash-key"
OWNER_HASH = "$argon2id$synthetic-placeholder"
NOW = datetime(2026, 12, 25, 0, 0, tzinfo=UTC)


def _submission_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "app_env": "test",
        "execution_mode": "practice",
        "broker_order_submission_enabled": True,
        "practice_order_submission_approved": True,
        "practice_account_is_dedicated": True,
        "practice_client_extensions_supported": True,
        "oanda_practice_token": FAKE_TOKEN,
        "oanda_practice_account_id": FAKE_ACCOUNT_ID,
        "practice_account_hash_key": ACCOUNT_HASH_KEY,
        "database_url": "postgresql://synthetic:synthetic@localhost/synthetic",
        "session_secret": SESSION_KEY,
        "owner_password_hash": OWNER_HASH,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


def _empty_state(cursor: str = "100") -> PracticeAccountState:
    return PracticeAccountState(
        currency="AUD",
        balance=Decimal("10000"),
        NAV=Decimal("10000"),
        unrealizedPL=Decimal("0"),
        pl=Decimal("0"),
        financing=Decimal("0"),
        commission=Decimal("0"),
        guaranteedExecutionFees=Decimal("0"),
        marginUsed=Decimal("0"),
        marginAvailable=Decimal("10000"),
        openTradeCount=0,
        openPositionCount=0,
        pendingOrderCount=0,
        lastTransactionID=cursor,
        orders=(),
        trades=(),
        positions=(),
    )


@pytest.mark.parametrize("missing_array", ["orders", "trades", "positions"])
def test_account_reconciliation_requires_every_snapshot_array(missing_array: str) -> None:
    payload = _empty_state().model_dump(mode="json", by_alias=True)
    payload.pop(missing_array)
    with pytest.raises(ValidationError):
        PracticeAccountState.model_validate(payload)


@pytest.mark.parametrize(
    "field,value",
    [("NAV", "9999"), ("marginAvailable", "8999")],
)
def test_account_snapshot_rejects_inconsistent_financial_totals(field: str, value: str) -> None:
    payload = _empty_state().model_dump(mode="json", by_alias=True)
    payload[field] = value
    with pytest.raises(ValidationError):
        PracticeAccountState.model_validate(payload)


def test_stop_loss_snapshot_requires_trade_link_and_no_unit_quantity() -> None:
    valid = {
        "id": "stop-1",
        "state": "PENDING",
        "type": "STOP_LOSS",
        "instrument": "EUR_USD",
        "tradeID": "trade-1",
        "price": "1.0900",
    }
    assert PracticeOpenOrder.model_validate(valid).trade_id == "trade-1"
    with pytest.raises(ValidationError):
        PracticeOpenOrder.model_validate({**valid, "units": "-1000"})
    with pytest.raises(ValidationError):
        PracticeOpenOrder.model_validate(
            {key: value for key, value in valid.items() if key != "tradeID"}
        )


class FakeReadClient:
    def __init__(
        self,
        states: list[PracticeAccountState | Any],
        pages: list[PracticeTransactionsPage | Any] | None = None,
    ) -> None:
        self.states = states
        self.pages = pages or []
        self.requested_cursors: list[str] = []

    def get_account_state(self) -> PracticeAccountState:
        state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        return state() if callable(state) else state

    def get_transactions_since(self, transaction_id: str) -> PracticeTransactionsPage:
        self.requested_cursors.append(transaction_id)
        if not self.pages:
            raise AssertionError("Unexpected transaction-history request")
        page = self.pages.pop(0) if len(self.pages) > 1 else self.pages[0]
        return page() if callable(page) else page


class FakeOrderClient:
    test_only_transport = True

    def __init__(
        self,
        response: object | Any | None = None,
        error: Exception | None = None,
    ) -> None:
        self.response = response
        self.error = error
        self.instructions: list[MarketOrderInstruction] = []

    def submit_market_order(self, instruction: MarketOrderInstruction) -> object:
        self.instructions.append(instruction)
        if self.error is not None:
            raise self.error
        if callable(self.response):
            return self.response(instruction)
        return self.response


def _market_instruction(client_id: str = "client-123") -> MarketOrderInstruction:
    return MarketOrderInstruction(
        instrument="EUR_USD",
        signed_units=Decimal("1000"),
        stop_loss_price=Decimal("1.09000"),
        client_extension_id=client_id,
        price_bound=Decimal("1.10040"),
    )


def _valid_order_response(
    client_id: str,
    units: str = "1000",
    account_balance: str = "10000",
) -> dict[str, object]:
    return {
        "orderCreateTransaction": {
            "id": "101",
            "type": "MARKET_ORDER",
            "accountID": FAKE_ACCOUNT_ID,
            "clientExtensions": {"id": client_id},
        },
        "orderFillTransaction": {
            "id": "102",
            "type": "ORDER_FILL",
            "accountID": FAKE_ACCOUNT_ID,
            "orderID": "101",
            "units": units,
            "price": "1.1002",
            "instrument": "EUR_USD",
            "accountBalance": account_balance,
            "pl": "0",
            "financing": "0",
            "commission": "0",
            "guaranteedExecutionFee": "0",
            "halfSpreadCost": "0",
            "tradeOpened": {
                "tradeID": "trade-gamma-3",
                "units": units,
                "price": "1.1002",
                "stopLossOrderID": "stop-delta-4",
            },
        },
        "relatedTransactionIDs": ["101", "102"],
        "lastTransactionID": "102",
    }


def _signal() -> Signal:
    return Signal(
        strategy_id="TEST",
        strategy_version="1.0.0",
        parameter_hash="a" * 64,
        instrument="EUR_USD",
        bar_end_utc=NOW,
        side="LONG",
        reason_codes=("TEST_SIGNAL",),
        stop_distance=Decimal("0.001"),
    )


def _instrument() -> InstrumentSpec:
    return InstrumentSpec(
        name="EUR_USD",
        type="CURRENCY",
        displayName="EUR/USD",
        pipLocation=-4,
        displayPrecision=5,
        tradeUnitsPrecision=0,
        minimumTradeSize="1",
        marginRate="0.05",
    )


def _risk_snapshot(
    signal: Signal,
    *,
    control_generation: int = 3,
    g1_passed: bool = True,
    g2_passed: bool = True,
) -> RiskSnapshotSource:
    context_inputs = RiskContext(
        signal=signal,
        now=NOW,
        quote_time=NOW,
        nav=Decimal("10000"),
        day_start_nav=Decimal("10000"),
        high_water_nav_adjusted=Decimal("10000"),
        price=Decimal("1.1002"),
        spread=Decimal("0.0002"),
        max_adverse_price_delta=Decimal("0.0002"),
        quote_to_account_rate=Decimal("1"),
        additional_cost_per_unit=Decimal("0.0001"),
        notional_per_unit_account=Decimal("1.1002"),
        margin_per_unit_account=Decimal("0.05501"),
        minimum_trade_size=Decimal("1"),
        trade_units_precision=0,
        market_tradeable=True,
        stream_healthy=True,
        database_available=True,
        data_gap=False,
        instrument_allowed=True,
        account_matches=True,
    )
    policy = RiskPolicy(max_spread_by_instrument={"EUR_USD": Decimal("0.0003")})
    account_hash = stable_account_hash(FAKE_ACCOUNT_ID, ACCOUNT_HASH_KEY)
    return RiskSnapshotSource(
        snapshot_id=hashlib.sha256(signal.model_dump_json().encode()).hexdigest(),
        scope_hash=account_hash,
        account_hash=account_hash,
        captured_at=NOW,
        reconciled_at=NOW,
        control_generation=control_generation,
        control_state="armed",
        submission_authorized=True,
        approved_instrument=signal.instrument,
        strategy_id=signal.strategy_id,
        strategy_version=signal.strategy_version,
        parameter_hash=signal.parameter_hash,
        risk_policy_hash=policy.policy_hash,
        strategy_frozen=True,
        risk_policy_approved=True,
        g1_passed=g1_passed,
        g1_evidence_hash="1" * 64 if g1_passed else None,
        g2_passed=g2_passed,
        g2_evidence_hash="2" * 64 if g2_passed else None,
        context_inputs=context_inputs,
    )


def _risk_context(signal: Signal, *, control_generation: int = 3) -> RiskContext:
    account_hash = stable_account_hash(FAKE_ACCOUNT_ID, ACCOUNT_HASH_KEY)
    policy = RiskPolicy(max_spread_by_instrument={"EUR_USD": Decimal("0.0003")})
    return build_authoritative_practice_context(
        _risk_snapshot(signal, control_generation=control_generation),
        signal=signal,
        expected_scope_hash=account_hash,
        expected_account_hash=account_hash,
        policy=policy,
        now=NOW,
    )


def _db_session() -> tuple[Any, Session]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    return engine, Session(engine, expire_on_commit=False)


def _service(
    *,
    settings: Settings | None = None,
    order_client: FakeOrderClient | None = None,
    read_client: FakeReadClient | None = None,
    allow_test_submission: bool = False,
) -> PracticeExecutionService:
    return PracticeExecutionService(
        settings or _submission_settings(),
        order_client=cast(Any, order_client),
        read_client=cast(Any, read_client),
        risk_engine=RiskEngine(RiskPolicy(max_spread_by_instrument={"EUR_USD": Decimal("0.0003")})),
        clock=lambda: NOW,
        allow_sqlite_for_tests=True,
        allow_test_submission=allow_test_submission,
    )


def _seed_clean_and_arm(
    session: Session,
    service: PracticeExecutionService,
) -> PracticeRuntimeControl:
    service.startup_pause(session)
    record = service.reconcile(session)
    assert record.status == "clean"
    return service.arm(session, confirmation="ARM PRACTICE")


def test_settings_require_all_explicit_practice_mutation_gates() -> None:
    valid = {
        "app_env": "test",
        "execution_mode": "practice",
        "broker_order_submission_enabled": True,
        "practice_order_submission_approved": True,
        "practice_account_is_dedicated": True,
        "practice_client_extensions_supported": True,
        "oanda_practice_token": FAKE_TOKEN,
        "oanda_practice_account_id": FAKE_ACCOUNT_ID,
        "practice_account_hash_key": ACCOUNT_HASH_KEY,
        "database_url": "postgresql://synthetic:synthetic@localhost/synthetic",
        "session_secret": SESSION_KEY,
        "owner_password_hash": OWNER_HASH,
    }
    assert Settings(_env_file=None, **valid).broker_order_submission_enabled  # type: ignore[arg-type]
    for gate in (
        "practice_order_submission_approved",
        "practice_account_is_dedicated",
        "practice_client_extensions_supported",
    ):
        invalid = {**valid, gate: False}
        with pytest.raises(ValidationError):
            Settings(_env_file=None, **invalid)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{**valid, "execution_mode": "simulation"})  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{**valid, "database_url": "sqlite:///unsafe.db"})  # type: ignore[arg-type]


def test_order_client_uses_fixed_practice_post_and_correlated_fok_stop() -> None:
    requests: list[httpx.Request] = []
    instruction = _market_instruction()

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(201, json=_valid_order_response(instruction.client_extension_id))

    with PracticeOrderClient(
        _submission_settings(),
        transport=httpx.MockTransport(handler),
    ) as client:
        result = client.submit_market_order(instruction)

    assert len(requests) == 1
    request = requests[0]
    assert request.method == "POST"
    assert request.url.scheme == "https"
    assert request.url.host == "api-fxpractice.oanda.com"
    assert request.url.path == f"/v3/accounts/{FAKE_ACCOUNT_ID}/orders"
    assert request.headers["authorization"] == f"Bearer {FAKE_TOKEN}"
    body = json.loads(request.content)
    order = body["order"]
    assert order["units"] == "1000"
    assert order["timeInForce"] == "FOK"
    assert order["positionFill"] == "OPEN_ONLY"
    assert order["stopLossOnFill"] == {"price": "1.09000", "timeInForce": "GTC"}
    assert order["priceBound"] == "1.10040"
    assert order["clientExtensions"]["id"] == instruction.client_extension_id
    assert order["tradeClientExtensions"]["id"] == instruction.client_extension_id
    assert result.last_transaction_id == "102"
    assert result.order_create_transaction is not None


def test_order_client_rechecks_every_gate_even_for_unvalidated_settings_copies() -> None:
    valid = _submission_settings()
    invalid_copies = (
        valid.model_copy(update={"execution_mode": "simulation"}),
        valid.model_copy(update={"broker_order_submission_enabled": False}),
        valid.model_copy(update={"practice_order_submission_approved": False}),
        valid.model_copy(update={"practice_account_is_dedicated": False}),
        valid.model_copy(update={"practice_client_extensions_supported": False}),
        valid.model_copy(update={"owner_password_hash": None}),
        valid.model_copy(update={"database_url": "sqlite:///unsafe.db"}),
        valid.model_copy(update={"oanda_practice_token": None}),
        valid.model_copy(update={"oanda_practice_account_id": "not-an-account-id"}),
    )
    for settings in invalid_copies:
        with pytest.raises(PracticeOrderError):
            PracticeOrderClient(settings)
    with pytest.raises(ValidationError):
        MarketOrderInstruction(
            instrument="EUR_USD",
            signed_units=Decimal("0"),
            stop_loss_price=Decimal("1.09000"),
            client_extension_id="not-zero",
        )
    with pytest.raises(ValidationError):
        MarketOrderInstruction(
            instrument="EUR_USD",
            signed_units=Decimal("NaN"),
            stop_loss_price=Decimal("1.09000"),
            client_extension_id="not-finite",
        )


@pytest.mark.parametrize("status", [302, 429, 500])
def test_mutation_redirect_throttle_and_server_errors_are_uncertain_without_retry(
    status: int,
) -> None:
    requests: list[httpx.Request] = []
    sentinel = "synthetic-private-error-body"

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(status, text=sentinel)

    with (
        PracticeOrderClient(
            _submission_settings(),
            transport=httpx.MockTransport(handler),
        ) as client,
        pytest.raises(PracticeSubmissionUncertain) as error,
    ):
        client.submit_market_order(_market_instruction())

    assert len(requests) == 1
    assert sentinel not in str(error.value)
    assert "api-fxtrade" not in str(error.value)


def test_mutation_timeout_and_malformed_or_mismatched_ack_are_uncertain() -> None:
    instruction = _market_instruction()
    handlers = [
        lambda _: (_ for _ in ()).throw(httpx.ReadTimeout("synthetic timeout")),
        lambda _: httpx.Response(201, json={"broken": "response"}),
        lambda _: httpx.Response(
            201,
            json={
                **_valid_order_response(instruction.client_extension_id),
                "orderCreateTransaction": {
                    "id": "101",
                    "type": "MARKET_ORDER",
                    "accountID": "999-888-7777777-666",
                    "clientExtensions": {"id": instruction.client_extension_id},
                },
            },
        ),
        lambda _: httpx.Response(
            201,
            json={
                **_valid_order_response(instruction.client_extension_id),
                "orderCreateTransaction": {
                    "id": "101",
                    "type": "MARKET_ORDER",
                    "clientExtensions": {"id": instruction.client_extension_id},
                },
            },
        ),
        lambda _: httpx.Response(
            201,
            json={
                **_valid_order_response(instruction.client_extension_id),
                "orderCreateTransaction": {
                    "id": "101",
                    "type": "MARKET_ORDER",
                    "accountID": FAKE_ACCOUNT_ID,
                    "clientExtensions": {"id": "unexpected-client-id"},
                },
            },
        ),
    ]
    for handler in handlers:
        requests: list[httpx.Request] = []

        def capture(
            request: httpx.Request,
            callback: Any = handler,
            request_list: list[httpx.Request] = requests,
        ) -> httpx.Response:
            request_list.append(request)
            return callback(request)

        with (
            PracticeOrderClient(
                _submission_settings(),
                transport=httpx.MockTransport(capture),
            ) as client,
            pytest.raises(PracticeSubmissionUncertain),
        ):
            client.submit_market_order(instruction)
        assert len(requests) == 1


@pytest.mark.parametrize(
    "invalid_field",
    [
        "wrong_side",
        "wrong_instrument",
        "outside_price_bound",
        "wrong_open_quantity",
        "missing_stop_correlation",
        "wrong_client_correlation",
        "missing_related_fill",
        "unexpected_reduce_event",
        "unknown_transaction_type",
    ],
)
def test_invalid_fill_attribution_is_persisted_unknown(invalid_field: str) -> None:
    def make_response(instruction: MarketOrderInstruction) -> PracticeOrderResponse:
        payload = _valid_order_response(
            instruction.client_extension_id,
            format(instruction.signed_units, "f"),
        )
        fill = payload["orderFillTransaction"]
        assert isinstance(fill, dict)
        trade_opened = fill["tradeOpened"]
        assert isinstance(trade_opened, dict)
        if invalid_field == "wrong_side":
            fill["units"] = format(-instruction.signed_units, "f")
            trade_opened["units"] = fill["units"]
        elif invalid_field == "wrong_instrument":
            fill["instrument"] = "GBP_USD"
        elif invalid_field == "outside_price_bound":
            fill["price"] = "1.1005"
            trade_opened["price"] = fill["price"]
        elif invalid_field == "wrong_open_quantity":
            trade_opened["units"] = "1"
        elif invalid_field == "missing_stop_correlation":
            trade_opened.pop("stopLossOrderID")
        elif invalid_field == "wrong_client_correlation":
            create = payload["orderCreateTransaction"]
            assert isinstance(create, dict)
            create["clientExtensions"] = {"id": "different-client"}
        elif invalid_field == "missing_related_fill":
            payload["relatedTransactionIDs"] = ["101"]
        elif invalid_field == "unexpected_reduce_event":
            fill["tradesClosed"] = [{"tradeID": "trade-foreign", "units": "10"}]
        elif invalid_field == "unknown_transaction_type":
            fill["type"] = "FUTURE_UNHANDLED_EVENT"
        return PracticeOrderResponse.model_validate(payload)

    engine, session = _db_session()
    fake_order = FakeOrderClient(response=make_response)
    service = _service(order_client=fake_order, read_client=FakeReadClient([_empty_state()]))
    try:
        control = _seed_clean_and_arm(session, service)
        signal = _signal()
        intent = service.submit(
            session,
            signal=signal,
            risk_snapshot=_risk_snapshot(signal, control_generation=control.generation),
            instrument=_instrument(),
        )
        assert intent.state == "unknown"
        assert service.read_control(session).state == "fault"  # type: ignore[union-attr]
        assert intent.error_code == "PRACTICE_SUBMISSION_UNCERTAIN"
    finally:
        session.close()
        engine.dispose()


def test_valid_partial_fill_is_preserved_and_faults_new_entries() -> None:
    engine, session = _db_session()

    def partial_response(instruction: MarketOrderInstruction) -> PracticeOrderResponse:
        payload = _valid_order_response(
            instruction.client_extension_id,
            format(instruction.signed_units / 2, "f"),
        )
        fill = payload["orderFillTransaction"]
        assert isinstance(fill, dict)
        trade_opened = fill["tradeOpened"]
        assert isinstance(trade_opened, dict)
        trade_opened["units"] = fill["units"]
        return PracticeOrderResponse.model_validate(payload)

    fake_order = FakeOrderClient(response=partial_response)
    service = _service(order_client=fake_order, read_client=FakeReadClient([_empty_state()]))
    try:
        control = _seed_clean_and_arm(session, service)
        signal = _signal()
        intent = service.submit(
            session,
            signal=signal,
            risk_snapshot=_risk_snapshot(signal, control_generation=control.generation),
            instrument=_instrument(),
        )
        assert intent.state == "part_filled"
        assert service.read_control(session).state == "fault"  # type: ignore[union-attr]
        assert intent.error_code == "UNEXPECTED_PARTIAL_FILL"
    finally:
        session.close()
        engine.dispose()


def test_definite_client_error_is_rejected_and_error_body_is_redacted() -> None:
    sentinel = "synthetic-token-do-not-echo"
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(400, json={"errorCode": "INVALID_ORDER", "message": sentinel})

    with (
        PracticeOrderClient(
            _submission_settings(),
            transport=httpx.MockTransport(handler),
        ) as client,
        pytest.raises(PracticeOrderRejected) as error,
    ):
        client.submit_market_order(_market_instruction())

    assert len(requests) == 1
    assert error.value.status_code == 400
    assert error.value.error_code == "INVALID_ORDER"
    assert sentinel not in str(error.value)


def test_read_only_state_and_transaction_cursor_use_documented_get_paths() -> None:
    requests: list[httpx.Request] = []
    account_payload = {
        "account": {
            "id": FAKE_ACCOUNT_ID,
            "currency": "AUD",
            "balance": "10000",
            "NAV": "10000",
            "unrealizedPL": "0",
            "pl": "0",
            "financing": "0",
            "commission": "0",
            "guaranteedExecutionFees": "0",
            "marginUsed": "1000",
            "marginAvailable": "9000",
            "openTradeCount": 0,
            "openPositionCount": 0,
            "pendingOrderCount": 0,
            "orders": [],
            "trades": [],
            "positions": [],
        },
        "lastTransactionID": "102",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/v3/accounts":
            return httpx.Response(200, json={"accounts": [{"id": FAKE_ACCOUNT_ID}]})
        if request.url.path == f"/v3/accounts/{FAKE_ACCOUNT_ID}":
            return httpx.Response(200, json=account_payload)
        if request.url.path == f"/v3/accounts/{FAKE_ACCOUNT_ID}/transactions/sinceid":
            return httpx.Response(
                200,
                json={
                    "transactions": [
                        {
                            "id": "101",
                            "type": "DAILY_FINANCING",
                            "accountID": FAKE_ACCOUNT_ID,
                        }
                    ],
                    "lastTransactionID": "102",
                },
            )
        raise AssertionError("Unexpected Practice GET path")

    settings = Settings(
        _env_file=None,
        execution_mode="practice",
        oanda_practice_token=FAKE_TOKEN,
        oanda_practice_account_id=FAKE_ACCOUNT_ID,
    )
    with PracticeReadOnlyClient(
        settings,
        transport=httpx.MockTransport(handler),
        sleeper=lambda _: None,
        monotonic=lambda: 1.0,
    ) as client:
        account_state = client.get_account_state()
        transactions = client.get_transactions_since("100")

    assert account_state.last_transaction_id == "102"
    assert account_state.orders == ()
    assert account_state.trades == ()
    assert FAKE_ACCOUNT_ID not in account_state.model_dump_json()
    assert transactions.last_transaction_id == "102"
    assert transactions.transactions[0].transaction_id == "101"
    assert all(request.method == "GET" for request in requests)
    tx_request = requests[-1]
    assert tx_request.url.params["id"] == "100"
    assert tx_request.url.host == "api-fxpractice.oanda.com"


def test_read_only_transaction_requires_exact_account_correlation() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v3/accounts":
            return httpx.Response(200, json={"accounts": [{"id": FAKE_ACCOUNT_ID}]})
        if request.url.path.endswith("/transactions/sinceid"):
            return httpx.Response(
                200,
                json={
                    "transactions": [{"id": "101", "type": "DAILY_FINANCING"}],
                    "lastTransactionID": "102",
                },
            )
        raise AssertionError("Unexpected Practice GET path")

    settings = Settings(
        _env_file=None,
        execution_mode="practice",
        oanda_practice_token=FAKE_TOKEN,
        oanda_practice_account_id=FAKE_ACCOUNT_ID,
    )
    with (
        PracticeReadOnlyClient(
            settings,
            transport=httpx.MockTransport(handler),
            sleeper=lambda _: None,
            monotonic=lambda: 1.0,
        ) as client,
        pytest.raises(PracticeAPIError, match="account could not be verified"),
    ):
        client.get_transactions_since("100")


def test_lifecycle_transition_table_allows_terminal_noop_and_rejects_illegal_moves() -> None:
    for state in IntentState:
        assert transition_state(state, state) == state
    assert transition_state(IntentState.CREATED, IntentState.RESERVED) == IntentState.RESERVED
    assert transition_state(IntentState.SUBMITTING, IntentState.UNKNOWN) == IntentState.UNKNOWN
    assert transition_state(IntentState.UNKNOWN, IntentState.FILLED) == IntentState.FILLED
    assert transition_state(IntentState.WORKING, IntentState.CANCELLED) == IntentState.CANCELLED
    for source, target in (
        (IntentState.CREATED, IntentState.FILLED),
        (IntentState.FILLED, IntentState.WORKING),
        (IntentState.REJECTED, IntentState.RESERVED),
    ):
        with pytest.raises(InvalidIntentTransition):
            transition_state(source, target)
    with pytest.raises(InvalidIntentTransition):
        transition_state("not-a-state", "filled")


def test_executor_lock_is_single_owner_with_local_sqlite_test_lock() -> None:
    engine, session = _db_session()
    try:
        first = _ExecutorLock(session, allow_sqlite_for_tests=True)
        second = _ExecutorLock(session, allow_sqlite_for_tests=True)
        with first:
            assert first.acquired is True
            with second:
                assert second.acquired is False
        with _ExecutorLock(session, allow_sqlite_for_tests=True) as after_release:
            assert after_release.acquired is True
    finally:
        session.close()
        engine.dispose()


def test_default_disabled_configuration_never_calls_order_transport() -> None:
    engine, session = _db_session()
    settings = Settings(
        _env_file=None,
        execution_mode="practice",
        oanda_practice_token=FAKE_TOKEN,
        oanda_practice_account_id=FAKE_ACCOUNT_ID,
        practice_account_hash_key=ACCOUNT_HASH_KEY,
        session_secret=SESSION_KEY,
    )
    fake_order = FakeOrderClient(response=object())
    service = _service(settings=settings, order_client=fake_order)
    signal = _signal()
    try:
        with pytest.raises(PracticeOrderError, match="disabled"):
            service.submit(
                session,
                signal=signal,
                risk_snapshot=_risk_snapshot(signal),
                instrument=_instrument(),
            )
        assert fake_order.instructions == []
        assert session.scalar(select(func.count()).select_from(PracticeOrderIntent)) == 0
        control = service.read_control(session)
        assert control is not None and control.state == "paused"
    finally:
        session.close()
        engine.dispose()


@pytest.mark.parametrize(
    ("g1_passed", "g2_passed", "blocked_code"),
    (
        (False, True, "G1_NOT_PASSED"),
        (True, False, "G2_NOT_PASSED"),
        (False, False, "G1_NOT_PASSED,G2_NOT_PASSED"),
    ),
)
def test_unpassed_research_gates_persist_blocked_intent_without_transport(
    g1_passed: bool,
    g2_passed: bool,
    blocked_code: str,
) -> None:
    engine, session = _db_session()
    fake_order = FakeOrderClient(response=object())
    service = _service(order_client=fake_order)
    signal = _signal()
    try:
        intent = service.submit(
            session,
            signal=signal,
            risk_snapshot=_risk_snapshot(
                signal,
                g1_passed=g1_passed,
                g2_passed=g2_passed,
            ),
            instrument=_instrument(),
        )

        assert intent.state == "blocked"
        assert intent.error_code == blocked_code
        assert fake_order.instructions == []
        assert intent.risk_snapshot_id is not None
        snapshot = session.get(PracticeRiskSnapshotRecord, intent.risk_snapshot_id)
        assert snapshot is not None
        payload = json.loads(snapshot.source_context_json)
        assert payload["g1_passed"] is g1_passed
        assert payload["g2_passed"] is g2_passed
    finally:
        session.close()
        engine.dispose()


def test_practice_submission_does_not_accept_caller_risk_context() -> None:
    engine, session = _db_session()
    fake_order = FakeOrderClient(response=object())
    service = _service(order_client=fake_order)
    signal = _signal()
    try:
        with pytest.raises(TypeError, match="unexpected keyword argument 'context'"):
            service.submit(
                session,
                signal=signal,
                context=_risk_context(signal),  # type: ignore[call-arg]
                instrument=_instrument(),
            )
        assert fake_order.instructions == []
        assert session.scalar(select(func.count()).select_from(PracticeOrderIntent)) == 0
    finally:
        session.close()
        engine.dispose()


def test_risk_context_binding_detects_post_build_account_state_changes() -> None:
    signal = _signal()
    bound = _risk_context(signal)
    fabricated = bound.model_copy(update={"nav": Decimal("999999999")})
    assert bound.risk_context_binding_hash == risk_context_binding_hash(bound)
    assert fabricated.risk_context_binding_hash != risk_context_binding_hash(fabricated)


def test_practice_reducing_signal_never_uses_the_entry_order_transport() -> None:
    engine, session = _db_session()
    fake_order = FakeOrderClient(response=object())
    service = _service(order_client=fake_order)
    flat_signal = _signal().model_copy(
        update={"side": "FLAT", "stop_distance": None, "reason_codes": ("EXIT",)}
    )
    try:
        intent = service.submit(
            session,
            signal=flat_signal,
            risk_snapshot=_risk_snapshot(flat_signal),
            instrument=_instrument(),
        )

        assert intent.state == "blocked"
        assert intent.error_code == "RISK_REDUCING_EXIT_REQUIRES_SEPARATE_CLOSE_PATH"
        assert fake_order.instructions == []
    finally:
        session.close()
        engine.dispose()


def test_short_exposure_sizing_uses_higher_price_than_short_fill_bound() -> None:
    signal = _signal().model_copy(update={"side": "SHORT"})
    context = _risk_context(signal)
    instrument = _instrument()

    short_fill_bound = _adverse_price_bound(context, instrument, Decimal("-1000"))
    conservative_exposure_price = _maximum_exposure_price(context, instrument)

    assert short_fill_bound == Decimal("1.10000")
    assert conservative_exposure_price == Decimal("1.10040")
    assert conservative_exposure_price > short_fill_bound


def test_concurrent_practice_submissions_cannot_bypass_executor_lock(tmp_path: Any) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'executor-lock.db'}")
    Base.metadata.create_all(engine)
    ready = Event()
    release = Event()

    class BlockingOrderClient(FakeOrderClient):
        def submit_market_order(self, instruction: MarketOrderInstruction) -> object:
            self.instructions.append(instruction)
            ready.set()
            if not release.wait(timeout=5):
                raise TimeoutError("Synthetic test release timed out")
            raise PracticeSubmissionUncertain("synthetic ambiguous response")

    blocking_order = BlockingOrderClient()
    unused_order = FakeOrderClient()
    settings = _submission_settings()
    service_a = _service(
        settings=settings,
        order_client=blocking_order,
        read_client=FakeReadClient([_empty_state()]),
    )
    service_b = _service(
        settings=settings,
        order_client=unused_order,
        read_client=FakeReadClient([_empty_state()]),
    )
    with Session(engine, expire_on_commit=False) as setup_session:
        service_a.startup_pause(setup_session)
        assert service_a.reconcile(setup_session).status == "clean"
        armed_control = service_a.arm(setup_session, confirmation="ARM PRACTICE")

    first_signal = _signal()
    second_signal = first_signal.model_copy(update={"bar_end_utc": NOW + timedelta(minutes=5)})

    def submit_first() -> PracticeOrderIntent:
        with Session(engine, expire_on_commit=False) as worker_session:
            return service_a.submit(
                worker_session,
                signal=first_signal,
                risk_snapshot=_risk_snapshot(
                    first_signal,
                    control_generation=armed_control.generation,
                ),
                instrument=_instrument(),
            )

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            first_future = pool.submit(submit_first)
            assert ready.wait(timeout=5)
            with Session(engine, expire_on_commit=False) as second_session:
                second = service_b.submit(
                    second_session,
                    signal=second_signal,
                    risk_snapshot=_risk_snapshot(
                        second_signal,
                        control_generation=armed_control.generation,
                    ),
                    instrument=_instrument(),
                )
            assert second.state == "blocked"
            assert second.error_code == "EXECUTOR_LOCK_UNAVAILABLE"
            assert unused_order.instructions == []
            release.set()
            first = first_future.result(timeout=5)

        assert first.state == "unknown"
        assert len(blocking_order.instructions) == 1
    finally:
        release.set()
        engine.dispose()


def test_fault_reset_requires_fresh_clean_reconciliation_without_broker_access() -> None:
    engine, session = _db_session()
    settings = _submission_settings(
        execution_mode="simulation",
        broker_order_submission_enabled=False,
        practice_order_submission_approved=False,
        practice_account_is_dedicated=False,
        practice_client_extensions_supported=False,
        oanda_practice_token=None,
    )
    service = _service(settings=settings)
    try:
        service.startup_pause(session)
        service.emergency_stop(session)
        with pytest.raises(PracticeOrderError):
            service.reset_fault(session, confirmation="RESET PRACTICE FAULT")

        control = service.read_control(session)
        assert control is not None and control.state == "fault"
        control.reconciliation_healthy = True
        control.last_reconciled_at = NOW
        session.commit()

        reset = service.reset_fault(session, confirmation="RESET PRACTICE FAULT")
        assert reset.state == "paused"
        assert reset.latch_reason == "owner_fault_reset"
        assert service.order_client is None
    finally:
        session.close()
        engine.dispose()


def test_runtime_always_starts_paused_and_converts_lost_send_ack_to_unknown() -> None:
    engine, session = _db_session()
    fake_order = FakeOrderClient(error=PracticeSubmissionUncertain("synthetic timeout"))
    read_client = FakeReadClient(
        [_empty_state()],
        pages=[
            PracticeTransactionsPage(
                transactions=(),
                lastTransactionID="100",
            )
        ],
    )
    service = _service(order_client=fake_order, read_client=read_client)
    try:
        control = service.startup_pause(session)
        assert control == 0
        record = service.reconcile(session)
        assert record.status == "clean"
        armed = service.arm(session, confirmation="ARM PRACTICE")
        assert armed.state == "armed"
        signal = _signal()
        intent = service.submit(
            session,
            signal=signal,
            risk_snapshot=_risk_snapshot(signal, control_generation=armed.generation),
            instrument=_instrument(),
        )
        assert intent.state == "unknown"
        assert fake_order.instructions
        assert len(fake_order.instructions) == 1
        assert service.read_control(session).state == "fault"  # type: ignore[union-attr]
        replay = service.submit(
            session,
            signal=signal,
            risk_snapshot=_risk_snapshot(signal, control_generation=armed.generation),
            instrument=_instrument(),
        )
        assert replay.id == intent.id
        assert len(fake_order.instructions) == 1
        assert service.reconcile(session).status == "drift"
        assert service.read_control(session).state == "fault"  # type: ignore[union-attr]
    finally:
        session.close()
        engine.dispose()


@pytest.mark.parametrize(
    ("reported_balance", "expected_status"),
    [("10000", "clean"), ("9999", "drift")],
)
def test_order_is_reserved_before_send_then_reconciled_without_duplicate_replay(
    reported_balance: str,
    expected_status: str,
) -> None:
    engine, session = _db_session()
    fake_order = FakeOrderClient(
        response=lambda instruction: PracticeOrderResponse.model_validate(
            _valid_order_response(
                instruction.client_extension_id,
                format(instruction.signed_units, "f"),
                reported_balance,
            )
        )
    )
    empty_state = _empty_state()

    def make_filled_state() -> PracticeAccountState:
        assert fake_order.instructions
        units = fake_order.instructions[0].signed_units
        unit_string = format(units, "f")
        return PracticeAccountState(
            currency="AUD",
            balance=Decimal("10000"),
            NAV=Decimal("10000"),
            unrealizedPL=Decimal("0"),
            pl=Decimal("0"),
            financing=Decimal("0"),
            commission=Decimal("0"),
            guaranteedExecutionFees=Decimal("0"),
            marginUsed=Decimal("1000"),
            marginAvailable=Decimal("9000"),
            openTradeCount=1,
            openPositionCount=1,
            pendingOrderCount=1,
            lastTransactionID="102",
            orders=(
                {
                    "id": "stop-delta-4",
                    "tradeID": "trade-gamma-3",
                    "state": "PENDING",
                    "type": "STOP_LOSS",
                    "instrument": "EUR_USD",
                    "price": "1.09920",
                },
            ),
            trades=(
                {
                    "id": "trade-gamma-3",
                    "state": "OPEN",
                    "instrument": "EUR_USD",
                    "currentUnits": unit_string,
                    "price": "1.1002",
                    "stopLossOrder": {
                        "id": "stop-delta-4",
                        "state": "PENDING",
                        "type": "STOP_LOSS",
                        "tradeID": "trade-gamma-3",
                        "price": "1.09920",
                    },
                },
            ),
            positions=(
                {
                    "instrument": "EUR_USD",
                    "long": {"units": unit_string},
                    "short": {"units": "0"},
                },
            ),
        )

    def make_transactions_page() -> PracticeTransactionsPage:
        assert fake_order.instructions
        client_id = fake_order.instructions[0].client_extension_id
        units = format(fake_order.instructions[0].signed_units, "f")
        return PracticeTransactionsPage.model_validate(
            {
                "transactions": [
                    {
                        "id": "101",
                        "type": "MARKET_ORDER",
                        "accountID": FAKE_ACCOUNT_ID,
                        "clientExtensions": {"id": client_id},
                    },
                    {
                        "id": "102",
                        "type": "ORDER_FILL",
                        "accountID": FAKE_ACCOUNT_ID,
                        "orderID": "101",
                        "units": units,
                        "price": "1.1002",
                        "instrument": "EUR_USD",
                        "accountBalance": reported_balance,
                        "pl": "0",
                        "financing": "0",
                        "commission": "0",
                        "guaranteedExecutionFee": "0",
                        "halfSpreadCost": "0",
                        "tradeOpened": {
                            "tradeID": "trade-gamma-3",
                            "units": units,
                            "price": "1.1002",
                            "stopLossOrderID": "stop-delta-4",
                        },
                    },
                ],
                "lastTransactionID": "102",
            }
        )

    read_client = FakeReadClient(
        [empty_state, make_filled_state],
        pages=[make_transactions_page],
    )
    service = _service(order_client=fake_order, read_client=read_client)
    try:
        armed_control = _seed_clean_and_arm(session, service)
        signal = _signal()
        intent = service.submit(
            session,
            signal=signal,
            risk_snapshot=_risk_snapshot(signal, control_generation=armed_control.generation),
            instrument=_instrument(),
        )
        assert intent.state == "filled"
        assert intent.dispatch_cutoff_at == NOW
        assert intent.risk_snapshot_id is not None
        assert intent.risk_decision_hash is not None
        assert len(intent.risk_decision_hash) == 64
        snapshots = list(session.scalars(select(PracticeRiskSnapshotRecord)))
        assert len(snapshots) == 1
        assert snapshots[0].id == intent.risk_snapshot_id
        assert snapshots[0].nav == Decimal("10000")
        assert snapshots[0].order_attempts_today == 0
        assert FAKE_ACCOUNT_ID not in snapshots[0].source_context_json
        assert FAKE_TOKEN not in snapshots[0].source_context_json
        assert len(fake_order.instructions) == 1
        assert fake_order.instructions[0].price_bound == Decimal("1.1004")
        assert fake_order.instructions[0].stop_loss_price == Decimal("1.09920")
        assert service.read_control(session).state == "paused"  # type: ignore[union-attr]
        assert service.read_control(session).reconciliation_healthy is False  # type: ignore[union-attr]

        duplicate = service.submit(
            session,
            signal=signal,
            risk_snapshot=_risk_snapshot(signal),
            instrument=_instrument(),
        )
        assert duplicate.id == intent.id
        assert len(fake_order.instructions) == 1

        record = service.reconcile(session)
        assert record.status == expected_status
        if expected_status == "clean":
            assert record.last_transaction_id == "102"
            assert service.read_control(session).state == "paused"  # type: ignore[union-attr]
            assert service.read_control(session).reconciliation_healthy is True  # type: ignore[union-attr]
            assert service.arm(session, confirmation="ARM PRACTICE").state == "armed"
        else:
            assert "ACCOUNT_BALANCE_MISMATCH" in json.loads(record.discrepancy_codes_json)
            assert service.read_control(session).last_transaction_id == "100"  # type: ignore[union-attr]
            assert service.read_control(session).state == "fault"  # type: ignore[union-attr]
            assert service.read_control(session).reconciliation_healthy is False  # type: ignore[union-attr]
            with pytest.raises(PracticeOrderError, match="Fault latch"):
                service.arm(session, confirmation="ARM PRACTICE")
        assert session.scalar(select(func.count()).select_from(PracticeBrokerTransaction)) == 2
        assert session.scalar(select(func.count()).select_from(PracticeTradeProjection)) == 1
        assert session.scalar(select(func.count()).select_from(PracticeReconciliationRecord)) == 2
        persisted_transactions = list(session.scalars(select(PracticeBrokerTransaction)))
        assert all(FAKE_ACCOUNT_ID not in row.event_json for row in persisted_transactions)
        audit_contexts = list(session.scalars(select(AuditEvent.context_json)))
        assert all(FAKE_ACCOUNT_ID not in context_json for context_json in audit_contexts)
        assert all(FAKE_TOKEN not in context_json for context_json in audit_contexts)
    finally:
        session.close()
        engine.dispose()


def test_reconciliation_does_not_assume_cursor_contiguity_or_accept_unmodeled_events() -> None:
    engine, session = _db_session()
    final_state = _empty_state("103")
    read_client = FakeReadClient(
        [_empty_state("100"), final_state, final_state],
        pages=[
            PracticeTransactionsPage.model_validate(
                {
                    "transactions": [
                        {
                            "id": "101",
                            "type": "DAILY_FINANCING",
                            "accountID": FAKE_ACCOUNT_ID,
                        },
                        {
                            "id": "103",
                            "type": "TRANSFER_FUNDS",
                            "accountID": FAKE_ACCOUNT_ID,
                        },
                    ],
                    "lastTransactionID": "103",
                }
            ),
            PracticeTransactionsPage.model_validate(
                {
                    "transactions": [],
                    "lastTransactionID": "103",
                }
            ),
        ],
    )
    service = _service(read_client=read_client)
    try:
        service.startup_pause(session)
        assert service.reconcile(session).status == "clean"
        first = service.reconcile(session)

        assert first.status == "drift"
        assert "UNRECONCILED_ACCOUNT_TRANSACTION" in json.loads(first.discrepancy_codes_json)
        assert read_client.requested_cursors == ["100"]
        control = service.read_control(session)
        assert control is not None
        assert control.last_transaction_id == "100"
        assert session.scalar(select(func.count()).select_from(PracticeBrokerTransaction)) == 2
    finally:
        session.close()
        engine.dispose()


@pytest.mark.parametrize(
    "transaction_ids",
    [
        ("101", "101"),
        ("102", "101"),
        ("99",),
    ],
)
def test_invalid_transaction_pages_persist_failure_without_advancing_cursor(
    transaction_ids: tuple[str, ...],
) -> None:
    engine, session = _db_session()
    page = PracticeTransactionsPage.model_validate(
        {
            "transactions": [
                {
                    "id": transaction_id,
                    "type": "ORDER_FILL",
                    "accountID": FAKE_ACCOUNT_ID,
                }
                for transaction_id in transaction_ids
            ],
            "lastTransactionID": "102",
        }
    )
    read_client = FakeReadClient([_empty_state("100"), _empty_state("102")], pages=[page])
    service = _service(read_client=read_client)
    try:
        service.startup_pause(session)
        assert service.reconcile(session).status == "clean"
        with pytest.raises(PracticeOrderError, match="reconciliation failed"):
            service.reconcile(session)
        control = service.read_control(session)
        assert control is not None
        assert control.state == "fault"
        assert control.reconciliation_healthy is False
        assert control.last_transaction_id == "100"
        failures = list(session.scalars(select(PracticeReconciliationRecord)))
        assert failures[-1].status == "failed"
    finally:
        session.close()
        engine.dispose()


def test_manual_broker_trade_causes_fault_without_cursor_advance() -> None:
    engine, session = _db_session()
    manual_trade_state = PracticeAccountState(
        currency="AUD",
        balance=Decimal("10000"),
        NAV=Decimal("10000"),
        unrealizedPL=Decimal("0"),
        pl=Decimal("0"),
        financing=Decimal("0"),
        commission=Decimal("0"),
        guaranteedExecutionFees=Decimal("0"),
        marginUsed=Decimal("1000"),
        marginAvailable=Decimal("9000"),
        openTradeCount=1,
        openPositionCount=1,
        pendingOrderCount=0,
        lastTransactionID="102",
        orders=(),
        trades=(
            {
                "id": "manual-trade-1",
                "state": "OPEN",
                "instrument": "EUR_USD",
                "currentUnits": "1000",
                "price": "1.1000",
                "stopLossOrder": {
                    "id": "manual-stop-1",
                    "state": "PENDING",
                    "type": "STOP_LOSS",
                    "tradeID": "manual-trade-1",
                    "price": "1.0900",
                },
            },
        ),
        positions=(
            {
                "instrument": "EUR_USD",
                "long": {"units": "1000"},
                "short": {"units": "0"},
            },
        ),
    )
    read_client = FakeReadClient(
        [_empty_state("100"), manual_trade_state],
        pages=[
            PracticeTransactionsPage.model_validate(
                {
                    "transactions": [
                        {
                            "id": "101",
                            "type": "ORDER_FILL",
                            "accountID": FAKE_ACCOUNT_ID,
                            "orderID": "1001",
                            "units": "1000",
                            "instrument": "EUR_USD",
                            "accountBalance": "10000",
                            "pl": "0",
                            "financing": "0",
                            "commission": "0",
                            "guaranteedExecutionFee": "0",
                            "halfSpreadCost": "0",
                            "tradeOpened": {
                                "tradeID": "manual-trade-1",
                                "units": "1000",
                                "price": "1.1000",
                                "stopLossOrderID": "manual-stop-1",
                            },
                        }
                    ],
                    "lastTransactionID": "102",
                }
            )
        ],
    )
    service = _service(read_client=read_client)
    try:
        service.startup_pause(session)
        assert service.reconcile(session).status == "clean"
        drift = service.reconcile(session)

        assert drift.status == "drift"
        discrepancies = json.loads(drift.discrepancy_codes_json)
        assert "UNATTRIBUTED_BROKER_TRADE" in discrepancies
        control = service.read_control(session)
        assert control is not None and control.state == "fault"
        assert control.reconciliation_healthy is False
        assert control.last_transaction_id == "100"
    finally:
        session.close()
        engine.dispose()


def test_blocked_risk_evaluation_persists_the_reservations_used_for_caps() -> None:
    engine, session = _db_session()
    fake_order = FakeOrderClient(response=object())
    service = _service(
        order_client=fake_order,
        read_client=FakeReadClient([_empty_state()]),
    )
    armed_control = _seed_clean_and_arm(session, service)
    account_hash = stable_account_hash(FAKE_ACCOUNT_ID, ACCOUNT_HASH_KEY)
    reservation_id = "00000000-0000-4000-8000-000000000099"
    session.add(
        PracticeOrderIntent(
            id=reservation_id,
            dedupe_key="f" * 64,
            execution_mode="practice",
            account_hash=account_hash,
            instrument="EUR_USD",
            strategy_id="TEST",
            strategy_version="1.0.0",
            parameter_hash="a" * 64,
            signal_time=NOW,
            signed_units=Decimal("100"),
            stop_loss_price=Decimal("1.09000"),
            estimated_loss=Decimal("50"),
            estimated_notional=Decimal("100"),
            estimated_margin=Decimal("25"),
            risk_policy_hash=service.risk_engine.policy.policy_hash,
            state="reserved",
            client_extension_id="synthetic-reservation",
            request_json="{}",
            created_at=NOW,
            updated_at=NOW,
        )
    )
    session.commit()

    signal = _signal().model_copy(update={"bar_end_utc": NOW + timedelta(minutes=5)})
    try:
        blocked = service.submit(
            session,
            signal=signal,
            risk_snapshot=_risk_snapshot(signal, control_generation=armed_control.generation),
            instrument=_instrument(),
        )

        assert blocked.state == "blocked"
        assert blocked.risk_evaluation_json is not None
        evaluation = json.loads(blocked.risk_evaluation_json)
        assert evaluation["reserved_intents"][0]["id"] == reservation_id
        assert evaluation["evaluated_context"]["open_positions"] == 1
        assert Decimal(evaluation["evaluated_context"]["open_and_reserved_stop_risk"]) == 50
        assert fake_order.instructions == []
    finally:
        session.close()
        engine.dispose()


def test_filled_trade_without_verified_stop_faults_and_keeps_old_cursor() -> None:
    engine, session = _db_session()
    fake_order = FakeOrderClient(
        response=lambda instruction: PracticeOrderResponse.model_validate(
            _valid_order_response(
                instruction.client_extension_id,
                format(instruction.signed_units, "f"),
            )
        )
    )

    def filled_without_stop() -> PracticeAccountState:
        assert fake_order.instructions
        units = format(fake_order.instructions[0].signed_units, "f")
        return PracticeAccountState(
            currency="AUD",
            balance=Decimal("10000"),
            NAV=Decimal("10000"),
            unrealizedPL=Decimal("0"),
            pl=Decimal("0"),
            financing=Decimal("0"),
            commission=Decimal("0"),
            guaranteedExecutionFees=Decimal("0"),
            marginUsed=Decimal("1000"),
            marginAvailable=Decimal("9000"),
            openTradeCount=1,
            openPositionCount=1,
            pendingOrderCount=0,
            lastTransactionID="102",
            orders=(),
            trades=(
                {
                    "id": "trade-gamma-3",
                    "state": "OPEN",
                    "instrument": "EUR_USD",
                    "currentUnits": units,
                    "price": "1.1002",
                },
            ),
            positions=(
                {
                    "instrument": "EUR_USD",
                    "long": {"units": units},
                    "short": {"units": "0"},
                },
            ),
        )

    def transaction_page() -> PracticeTransactionsPage:
        assert fake_order.instructions
        client_id = fake_order.instructions[0].client_extension_id
        units = format(fake_order.instructions[0].signed_units, "f")
        return PracticeTransactionsPage.model_validate(
            {
                "transactions": [
                    {
                        "id": "101",
                        "type": "MARKET_ORDER",
                        "accountID": FAKE_ACCOUNT_ID,
                        "clientExtensions": {"id": client_id},
                    },
                    {
                        "id": "102",
                        "type": "ORDER_FILL",
                        "accountID": FAKE_ACCOUNT_ID,
                        "orderID": "101",
                        "units": units,
                        "price": "1.1002",
                        "instrument": "EUR_USD",
                        "accountBalance": "10000",
                        "pl": "0",
                        "financing": "0",
                        "commission": "0",
                        "guaranteedExecutionFee": "0",
                        "halfSpreadCost": "0",
                        "tradeOpened": {
                            "tradeID": "trade-gamma-3",
                            "units": units,
                            "price": "1.1002",
                            "stopLossOrderID": "stop-delta-4",
                        },
                    },
                ],
                "lastTransactionID": "102",
            }
        )

    read_client = FakeReadClient(
        [_empty_state("100"), filled_without_stop],
        pages=[transaction_page],
    )
    service = _service(order_client=fake_order, read_client=read_client)
    try:
        service.startup_pause(session)
        assert service.reconcile(session).status == "clean"
        armed_control = service.arm(session, confirmation="ARM PRACTICE")
        signal = _signal()
        intent = service.submit(
            session,
            signal=signal,
            risk_snapshot=_risk_snapshot(signal, control_generation=armed_control.generation),
            instrument=_instrument(),
        )
        assert intent.state == "filled"

        record = service.reconcile(session)

        assert record.status == "drift"
        assert "OPEN_TRADE_MISSING_STOP" in json.loads(record.discrepancy_codes_json)
        control = service.read_control(session)
        assert control is not None and control.state == "fault"
        assert control.last_transaction_id == "100"
    finally:
        session.close()
        engine.dispose()


def test_short_market_order_uses_signed_units_and_adverse_lower_price_bound() -> None:
    engine, session = _db_session()
    fake_order = FakeOrderClient(
        response=lambda instruction: PracticeOrderResponse.model_validate(
            _valid_order_response(
                instruction.client_extension_id,
                format(instruction.signed_units, "f"),
            )
        )
    )
    read_client = FakeReadClient([_empty_state()])
    service = _service(order_client=fake_order, read_client=read_client)
    signal = _signal().model_copy(update={"side": "SHORT"})
    try:
        armed_control = _seed_clean_and_arm(session, service)
        intent = service.submit(
            session,
            signal=signal,
            risk_snapshot=_risk_snapshot(signal, control_generation=armed_control.generation),
            instrument=_instrument(),
        )

        assert intent.state == "filled"
        assert fake_order.instructions[0].signed_units < 0
        assert fake_order.instructions[0].price_bound == Decimal("1.1000")
        assert fake_order.instructions[0].stop_loss_price == Decimal("1.10120")
    finally:
        session.close()
        engine.dispose()


@pytest.mark.parametrize(
    ("reported_account", "expected_failure"),
    [
        ("999-888-7777777-666", "account_mismatch"),
        ("same-account", "unstable_snapshot"),
    ],
)
def test_reconcile_faults_closed_on_account_mismatch_or_unstable_cursor(
    reported_account: str,
    expected_failure: str,
) -> None:
    engine, session = _db_session()
    states = (
        [_empty_state("100"), _empty_state("101")]
        if expected_failure == "account_mismatch"
        else [
            _empty_state("100"),
            _empty_state("101"),
            _empty_state("102"),
            _empty_state("103"),
        ]
    )
    transaction_account = (
        reported_account if expected_failure == "account_mismatch" else FAKE_ACCOUNT_ID
    )
    read_client = FakeReadClient(
        states,
        pages=[
            PracticeTransactionsPage.model_validate(
                {
                    "transactions": [
                        {
                            "id": "101" if expected_failure == "account_mismatch" else "104",
                            "type": "DAILY_FINANCING",
                            "accountID": transaction_account,
                        }
                    ],
                    "lastTransactionID": (
                        "101" if expected_failure == "account_mismatch" else "104"
                    ),
                }
            )
        ],
    )
    service = _service(read_client=read_client)
    try:
        service.startup_pause(session)
        assert service.reconcile(session).status == "clean"

        if expected_failure == "unstable_snapshot":
            with pytest.raises(PracticeOrderError, match="reconciliation failed"):
                service.reconcile(session)
            assert read_client.requested_cursors == ["100"] * 3
            assert (
                session.scalar(select(func.count()).select_from(PracticeReconciliationRecord)) == 2
            )
            failures = list(session.scalars(select(PracticeReconciliationRecord)))
            assert failures[-1].status == "failed"
            assert json.loads(failures[-1].discrepancy_codes_json) == ["RECONCILIATION_FAILED"]
        else:
            record = service.reconcile(session)
            assert record.status == "drift"
            assert json.loads(record.discrepancy_codes_json) == ["ACCOUNT_MISMATCH"]
            assert session.scalar(select(func.count()).select_from(PracticeBrokerTransaction)) == 0

        control = service.read_control(session)
        assert control is not None and control.state == "fault"
        assert control.reconciliation_healthy is False
        assert control.last_transaction_id == "100"
    finally:
        session.close()
        engine.dispose()


def test_startup_recovery_never_replays_submitting_intents() -> None:
    engine, session = _db_session()
    settings = _submission_settings()
    account_hash = stable_account_hash(FAKE_ACCOUNT_ID, ACCOUNT_HASH_KEY)
    control_id = practice_control_id(account_hash)
    service = PracticeExecutionService(settings, clock=lambda: NOW, allow_sqlite_for_tests=True)
    try:
        session.add(
            PracticeRuntimeControl(
                id=control_id,
                execution_mode="practice",
                account_hash=account_hash,
                state="armed",
                generation=2,
                reconciliation_healthy=True,
                updated_at=NOW,
            )
        )
        session.add(
            PracticeOrderIntent(
                id="intent-startup-1",
                dedupe_key="d" * 64,
                execution_mode="practice",
                account_hash=account_hash,
                instrument="EUR_USD",
                strategy_id="TEST",
                strategy_version="1",
                parameter_hash="b" * 64,
                signal_time=NOW,
                signed_units=Decimal("1000"),
                stop_loss_price=Decimal("1.09000"),
                estimated_loss=Decimal("2"),
                estimated_notional=Decimal("1100"),
                estimated_margin=Decimal("55"),
                risk_policy_hash="c" * 64,
                state="submitting",
                client_extension_id="client-startup",
                request_json="{}",
                created_at=NOW,
                updated_at=NOW,
            )
        )
        session.commit()

        recovered_count = service.startup_pause(session)
        intent = session.get(PracticeOrderIntent, "intent-startup-1")
        control = session.get(PracticeRuntimeControl, control_id)

        assert recovered_count == 1
        assert intent is not None and intent.state == "unknown"
        assert control is not None and control.state == "fault"
        assert control.reconciliation_healthy is False
        assert session.scalar(select(func.count()).select_from(AuditEvent)) == 2
    finally:
        session.close()
        engine.dispose()


def test_account_switch_creates_new_scope_and_pauses_the_previous_account() -> None:
    engine, session = _db_session()
    settings_a = _submission_settings()
    service_a = _service(
        settings=settings_a,
        order_client=FakeOrderClient(response=object()),
        allow_test_submission=True,
    )
    account_hash_a = stable_account_hash(FAKE_ACCOUNT_ID, ACCOUNT_HASH_KEY)
    control_id_a = practice_control_id(account_hash_a)
    try:
        service_a.startup_pause(session)
        control_a = service_a.read_control(session)
        assert control_a is not None
        control_a.state = "armed"
        control_a.reconciliation_healthy = True
        control_a.last_reconciled_at = NOW
        session.commit()

        account_id_b = "222-333-4444444-555"
        settings_b = _submission_settings(oanda_practice_account_id=account_id_b)
        service_b = _service(settings=settings_b)
        service_b.startup_pause(session)

        account_hash_b = stable_account_hash(account_id_b, ACCOUNT_HASH_KEY)
        control_b = service_b.read_control(session)
        control_a = session.get(PracticeRuntimeControl, control_id_a)
        assert control_b is not None and control_a is not None
        assert control_b.id != control_a.id
        assert control_b.account_hash == account_hash_b
        assert control_a.state == "paused"
        assert control_a.latch_reason == "account_scope_changed"
        assert control_a.reconciliation_healthy is False
        assert control_b.state == "paused"
        assert control_b.reconciliation_healthy is False

        fake_order = cast(FakeOrderClient, service_a.order_client)
        signal = _signal()
        blocked = service_a.submit(
            session,
            signal=signal,
            risk_snapshot=_risk_snapshot(
                signal,
                control_generation=control_a.generation,
            ),
            instrument=_instrument(),
        )
        assert blocked.state == "blocked"
        assert fake_order.instructions == []
    finally:
        session.close()
        engine.dispose()


def test_activity_and_audit_routes_only_return_the_active_account(tmp_path: Any) -> None:
    from argon2 import PasswordHasher

    account_hash_a = stable_account_hash(FAKE_ACCOUNT_ID, ACCOUNT_HASH_KEY)
    account_hash_b = stable_account_hash("222-333-4444444-555", ACCOUNT_HASH_KEY)
    settings = Settings(
        _env_file=None,
        app_env="test",
        app_public_origin="https://lab.example",
        execution_mode="practice",
        database_url="sqlite:///unused-by-injected-engine",
        session_secret=SESSION_KEY,
        owner_password_hash=PasswordHasher().hash("synthetic-test-password"),
        oanda_practice_account_id=FAKE_ACCOUNT_ID,
        practice_account_hash_key=ACCOUNT_HASH_KEY,
    )
    engine = create_engine(f"sqlite:///{tmp_path / 'account-scope.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        for account_hash, suffix in ((account_hash_a, "a"), (account_hash_b, "b")):
            session.add(
                PracticeOrderIntent(
                    id=f"intent-{suffix}",
                    dedupe_key=suffix * 64,
                    execution_mode="practice",
                    account_hash=account_hash,
                    instrument="EUR_USD",
                    strategy_id="TEST",
                    strategy_version="1.0.0",
                    parameter_hash="a" * 64,
                    signal_time=NOW,
                    signed_units=Decimal("1000"),
                    stop_loss_price=Decimal("1.0900"),
                    estimated_loss=Decimal("1"),
                    estimated_notional=Decimal("1100"),
                    estimated_margin=Decimal("55"),
                    risk_policy_hash="b" * 64,
                    state="blocked",
                    client_extension_id=f"client-{suffix}",
                    request_json="{}",
                    created_at=NOW,
                    updated_at=NOW,
                )
            )
            session.add(
                AuditEvent(
                    id=f"audit-{suffix}",
                    actor="engine",
                    event_type="practice.scope_test",
                    request_id=f"request-{suffix}",
                    context_json="{}",
                    account_hash=account_hash,
                    created_at=NOW,
                )
            )
        session.commit()

    try:
        with TestClient(
            create_app(settings, database_engine=engine),
            base_url="https://lab.example",
        ) as client:
            unauthenticated = client.get("/api/v1/engine/activity")
            assert unauthenticated.status_code == 401
            assert unauthenticated.json()["code"] == "unauthorized"
            login = client.post(
                "/api/v1/auth/login",
                headers={"Origin": "https://lab.example"},
                json={"password": "synthetic-test-password"},
            )
            assert login.status_code == 200
            activity = client.get("/api/v1/engine/activity")
            audit = client.get("/api/v1/engine/audit")
            oversized_page = client.get("/api/v1/engine/activity?limit=101")

        assert activity.status_code == 200
        assert [item["id"] for item in activity.json()["items"]] == ["intent-a"]
        assert activity.json()["mode"] == "practice"
        assert activity.json()["source"] == "practice"
        assert activity.json()["asOf"]
        assert activity.headers["x-request-id"]
        assert oversized_page.status_code == 422
        assert oversized_page.json()["code"] == "invalid_request"
        assert oversized_page.headers["x-request-id"] == oversized_page.json()["requestId"]
        assert audit.status_code == 200
        assert "audit-a" in {item["id"] for item in audit.json()["items"]}
        assert "audit-b" not in {item["id"] for item in audit.json()["items"]}
        assert audit.json()["mode"] == "practice"
        assert audit.json()["source"] == "practice"
        assert audit.json()["asOf"]
    finally:
        engine.dispose()


def test_owner_controls_require_session_csrf_origin_and_recent_auth(tmp_path: Any) -> None:
    from argon2 import PasswordHasher

    settings = Settings(
        _env_file=None,
        app_env="test",
        app_public_origin="https://lab.example",
        execution_mode="practice",
        database_url="sqlite:///unused-by-injected-engine",
        session_secret=SESSION_KEY,
        owner_password_hash=PasswordHasher().hash("synthetic-test-password"),
        oanda_practice_account_id=FAKE_ACCOUNT_ID,
        practice_account_hash_key=ACCOUNT_HASH_KEY,
    )
    engine = create_engine(f"sqlite:///{tmp_path / 'engine-controls.db'}")
    Base.metadata.create_all(engine)
    with TestClient(
        create_app(settings, database_engine=engine),
        base_url="https://lab.example",
    ) as client:
        assert client.get("/api/v1/engine/status").status_code == 401
        assert client.post("/api/v1/engine/pause").status_code == 401
        reduction_confirmation = {
            "previewId": "00000000-0000-4000-8000-000000000001",
            "confirmation": "CONFIRM FLATTEN deadbeef00",
        }
        assert (
            client.post(
                "/api/v1/engine/risk-reductions/confirm",
                json=reduction_confirmation,
            ).status_code
            == 401
        )
        login = client.post(
            "/api/v1/auth/login",
            headers={"Origin": "https://lab.example"},
            json={"password": "synthetic-test-password"},
        )
        assert login.status_code == 200
        csrf_token = login.json()["csrfToken"]
        confirm_url = "/api/v1/engine/risk-reductions/confirm"
        confirm_headers = {
            "Origin": "https://lab.example",
            "X-CSRF-Token": csrf_token,
        }
        assert (
            client.post(
                confirm_url,
                json=reduction_confirmation,
                headers={"Origin": "https://lab.example"},
            ).status_code
            == 403
        )
        session_token = client.cookies.get(SESSION_COOKIE)
        assert session_token is not None
        with Session(engine) as auth_session:
            persisted_session = auth_session.scalar(
                select(AuthSession).where(
                    AuthSession.token_hash == hashlib.sha256(session_token.encode()).hexdigest()
                )
            )
            assert persisted_session is not None
            persisted_session.created_at = datetime.now(UTC) - timedelta(minutes=6)
            auth_session.commit()
        assert (
            client.post(
                confirm_url,
                json=reduction_confirmation,
                headers=confirm_headers,
            ).status_code
            == 403
        )
        with Session(engine) as auth_session:
            persisted_session = auth_session.scalar(
                select(AuthSession).where(
                    AuthSession.token_hash == hashlib.sha256(session_token.encode()).hexdigest()
                )
            )
            assert persisted_session is not None
            persisted_session.created_at = datetime.now(UTC)
            auth_session.commit()
        with Session(engine) as reduction_session:
            reduction_session.add(
                PracticeRiskReductionIntent(
                    id="00000000-0000-4000-8000-000000000001",
                    execution_mode="practice",
                    account_hash=stable_account_hash(FAKE_ACCOUNT_ID, ACCOUNT_HASH_KEY),
                    action="flatten",
                    idempotency_key_hash="f" * 64,
                    plan_hash="deadbeef00" + "0" * 54,
                    plan_json='{"request":{"action":"flatten","target_id":null,"requested_units":null},"targets":[]}',
                    state="previewed",
                    expires_at=datetime.now(UTC) + timedelta(minutes=1),
                    created_at=datetime.now(UTC),
                    updated_at=datetime.now(UTC),
                )
            )
            reduction_session.commit()
        assert (
            client.post(
                confirm_url,
                json=reduction_confirmation,
                headers=confirm_headers,
            ).status_code
            == 503
        )
        assert (
            client.post(
                "/api/v1/engine/pause",
                headers={"Origin": "https://lab.example"},
            ).status_code
            == 403
        )
        paused = client.post(
            "/api/v1/engine/pause",
            headers={"Origin": "https://lab.example", "X-CSRF-Token": csrf_token},
        )
        assert paused.status_code == 200
        assert paused.json()["state"] == "paused"
        stopped = client.post(
            "/api/v1/engine/emergency-stop",
            headers={"Origin": "https://lab.example", "X-CSRF-Token": csrf_token},
        )
        assert stopped.status_code == 200
        assert stopped.json()["state"] == "fault"
        arm = client.post(
            "/api/v1/engine/arm",
            headers={"Origin": "https://lab.example", "X-CSRF-Token": csrf_token},
            json={"confirmation": "ARM PRACTICE"},
        )
        assert arm.status_code == 409
        assert client.get("/api/v1/engine/status").json()["state"] == "fault"
        assert SESSION_COOKIE in client.cookies
        with Session(engine) as audit_session:
            owner_events = list(
                audit_session.scalars(select(AuditEvent).where(AuditEvent.actor == "owner"))
            )
            assert {event.event_type for event in owner_events} == {
                "practice.paused",
                "practice.emergency_stop",
            }
            assert all(SESSION_KEY not in event.context_json for event in owner_events)
    engine.dispose()
