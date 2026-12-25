from __future__ import annotations

from datetime import UTC, timedelta
from decimal import Decimal
from typing import Any, cast

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.brokers.oanda_practice_orders import PracticeOrderError
from backend.core.identity import stable_account_hash
from backend.execution.practice import PracticeExecutionService
from backend.execution.reductions import (
    PREVIEW_LIFETIME,
    ReductionTransportResult,
    RiskReductionDisabled,
    RiskReductionRequest,
    RiskReductionService,
)
from backend.storage.models import (
    PracticeOrderIntent,
    PracticeRiskReductionIntent,
    PracticeRuntimeControl,
    PracticeTradeProjection,
)
from tests.test_phase4_execution import (
    ACCOUNT_HASH_KEY,
    FAKE_ACCOUNT_ID,
    NOW,
    _db_session,
    _service,
    _submission_settings,
)


class FakeReductionTransport:
    test_only_transport = True

    def __init__(
        self,
        result: ReductionTransportResult | None = None,
        error: Exception | None = None,
    ) -> None:
        self.result = result or ReductionTransportResult(
            status="completed",
            result_code="MOCK_COMPLETED",
        )
        self.error = error
        self.calls: list[dict[str, object]] = []

    def execute(self, *, plan: dict[str, object]) -> ReductionTransportResult:
        self.calls.append(plan)
        if self.error is not None:
            raise self.error
        return self.result


def _request(
    action: str,
    *,
    key: str = "idempotency-key-0001",
    target_id: str | None = None,
    units: str | None = None,
) -> RiskReductionRequest:
    return RiskReductionRequest.model_validate(
        {
            "action": action,
            "idempotency_key": key,
            "target_id": target_id,
            "requested_units": units,
        }
    )


def _seed_control_and_trade(
    session: Session,
    service: PracticeExecutionService,
    *,
    units: Decimal = Decimal("1000"),
) -> PracticeRuntimeControl:
    control = service.ensure_control(session)
    control.state = "paused"
    control.generation = 4
    control.reconciliation_healthy = True
    control.last_reconciled_at = NOW
    control.updated_at = NOW
    session.add(
        PracticeTradeProjection(
            id="trade-projection-1",
            execution_mode="practice",
            account_hash=stable_account_hash(FAKE_ACCOUNT_ID, ACCOUNT_HASH_KEY),
            broker_trade_id="broker-trade-1",
            instrument="EUR_USD",
            signed_units=units,
            entry_price=Decimal("1.10000"),
            state="open",
            updated_at=NOW,
        )
    )
    session.commit()
    return control


def _setup(
    *,
    transport: FakeReductionTransport | None = None,
    clock: Any = lambda: NOW,
) -> tuple[Any, Session, PracticeExecutionService, RiskReductionService]:
    engine, session = _db_session()
    execution = _service(settings=_submission_settings())
    execution.clock = clock
    _seed_control_and_trade(session, execution)
    reductions = RiskReductionService(
        _submission_settings(),
        execution,
        transport=transport,
        clock=clock,
    )
    return engine, session, execution, reductions


def test_close_preview_is_exact_expiring_and_idempotent() -> None:
    engine, session, _execution, reductions = _setup()
    request = _request("close_trade", target_id="broker-trade-1", units="400")
    try:
        first = reductions.preview(session, request)
        same = reductions.preview(session, request)
        assert same.id == first.id
        assert first.state == "previewed"
        assert first.targets[0].signed_units == Decimal("-400")
        assert first.expires_at == NOW + PREVIEW_LIFETIME
        assert first.mock_only is True
        with pytest.raises(PracticeOrderError, match="exceeds"):
            reductions.preview(
                session,
                _request(
                    "close_trade",
                    key="idempotency-key-0002",
                    target_id="broker-trade-1",
                    units="1001",
                ),
            )
        with pytest.raises(PracticeOrderError, match="conflicts"):
            reductions.preview(
                session,
                _request(
                    "close_trade",
                    target_id="broker-trade-1",
                    units="500",
                ),
            )
    finally:
        session.close()
        engine.dispose()


@pytest.mark.parametrize(
    ("transport_result", "expected_state", "expected_control_state"),
    [
        ("completed", "completed", "paused"),
        ("partial", "partial", "fault"),
        ("unknown", "unknown", "fault"),
    ],
)
def test_flatten_confirmation_is_mock_only_scoped_and_never_retried(
    transport_result: str,
    expected_state: str,
    expected_control_state: str,
) -> None:
    result = ReductionTransportResult(
        status=transport_result,  # type: ignore[arg-type]
        result_code=f"MOCK_{transport_result.upper()}",
    )
    transport = FakeReductionTransport(result=result)
    engine, session, execution, reductions = _setup(transport=transport)
    session.add(
        PracticeOrderIntent(
            id="entry-intent-1",
            dedupe_key="d" * 64,
            execution_mode="practice",
            account_hash=stable_account_hash(FAKE_ACCOUNT_ID, ACCOUNT_HASH_KEY),
            instrument="EUR_USD",
            strategy_id="TEST",
            strategy_version="1",
            parameter_hash="a" * 64,
            signal_time=NOW,
            signed_units=Decimal("-200"),
            stop_loss_price=Decimal("1.11000"),
            estimated_loss=Decimal("2"),
            estimated_notional=Decimal("220"),
            estimated_margin=Decimal("11"),
            risk_policy_hash="b" * 64,
            state="working",
            client_extension_id="client-working",
            broker_order_id="broker-order-1",
            request_json="{}",
            created_at=NOW,
            updated_at=NOW,
        )
    )
    session.commit()
    try:
        preview = reductions.preview(
            session,
            _request("flatten"),
        )
        assert {target.kind for target in preview.targets} == {"close_trade", "cancel_order"}
        assert next(
            target.signed_units for target in preview.targets if target.kind == "close_trade"
        ) == Decimal("-1000")
        assert "broker-order-1" not in preview.model_dump_json()
        result = reductions.confirm(
            session,
            preview_id=preview.id,
            confirmation=preview.confirmation,
        )
        repeated = reductions.confirm(
            session,
            preview_id=preview.id,
            confirmation=preview.confirmation,
        )
        repeated_preview = reductions.preview(
            session,
            _request("flatten"),
        )
        control = execution.read_control(session)
        stored = session.scalar(
            select(PracticeRiskReductionIntent).where(PracticeRiskReductionIntent.id == preview.id)
        )
        assert result.state == expected_state
        assert repeated.state == expected_state
        assert repeated_preview.id == preview.id
        assert repeated_preview.state == expected_state
        assert len(transport.calls) == 1
        assert transport.calls[0]["increases_exposure"] is False
        assert control is not None and control.state == expected_control_state
        assert control.reconciliation_healthy is False
        assert stored is not None
        assert stored.dispatch_cutoff_at is not None
        assert stored.dispatch_cutoff_at.replace(tzinfo=UTC) == NOW
    finally:
        session.close()
        engine.dispose()


def test_expired_preview_and_missing_fake_transport_never_dispatch() -> None:
    now = [NOW]
    transport = FakeReductionTransport()
    engine, session, _execution, reductions = _setup(
        transport=transport,
        clock=lambda: now[0],
    )
    disabled = RiskReductionService(
        _submission_settings(),
        _execution,
        transport=None,
        clock=lambda: now[0],
    )
    try:
        preview = reductions.preview(
            session,
            _request("close_trade", target_id="broker-trade-1", units="500"),
        )
        with pytest.raises(RiskReductionDisabled):
            disabled.confirm(
                session,
                preview_id=preview.id,
                confirmation=preview.confirmation,
            )
        now[0] += PREVIEW_LIFETIME + timedelta(seconds=1)
        expired = reductions.confirm(
            session,
            preview_id=preview.id,
            confirmation=preview.confirmation,
        )
        assert expired.state == "expired"
        assert transport.calls == []
    finally:
        session.close()
        engine.dispose()


def test_unknown_transport_exception_faults_and_blocks_replay() -> None:
    transport = FakeReductionTransport(error=TimeoutError("synthetic lost acknowledgement"))
    engine, session, execution, reductions = _setup(transport=transport)
    try:
        preview = reductions.preview(
            session,
            _request("close_trade", target_id="broker-trade-1", units="1000"),
        )
        first = reductions.confirm(
            session,
            preview_id=preview.id,
            confirmation=preview.confirmation,
        )
        second = reductions.confirm(
            session,
            preview_id=preview.id,
            confirmation=preview.confirmation,
        )
        control = execution.read_control(session)
        assert first.state == second.state == "unknown"
        assert len(transport.calls) == 1
        assert control is not None and control.state == "fault"
        assert control.latch_reason == "risk_reduction_uncertain"
    finally:
        session.close()
        engine.dispose()


def test_startup_marks_only_active_account_reduction_unknown_without_replay() -> None:
    engine, session, execution, reductions = _setup(transport=FakeReductionTransport())
    account_hash_b = stable_account_hash("222-333-4444444-555", ACCOUNT_HASH_KEY)
    preview = reductions.preview(
        session,
        _request("close_trade", target_id="broker-trade-1", units="1000"),
    )
    current = session.get(PracticeRiskReductionIntent, preview.id)
    assert current is not None
    current.state = "submitting"
    session.add(
        PracticeRiskReductionIntent(
            id="other-account-reduction",
            execution_mode="practice",
            account_hash=account_hash_b,
            action="flatten",
            idempotency_key_hash="c" * 64,
            plan_hash="d" * 64,
            plan_json="{}",
            state="submitting",
            expires_at=NOW + PREVIEW_LIFETIME,
            dispatch_cutoff_at=NOW,
            created_at=NOW,
            updated_at=NOW,
        )
    )
    session.commit()
    try:
        recovered = execution.startup_pause(session)
        control = execution.read_control(session)
        other = session.get(PracticeRiskReductionIntent, "other-account-reduction")
        assert recovered == 1
        assert current.state == "unknown"
        assert other is not None and other.account_hash == account_hash_b
        assert other.state == "submitting"
        assert control is not None and control.state == "fault"
        assert control.latch_reason == "incomplete_intent_recovery"
        assert cast(FakeReductionTransport, reductions.transport).calls == []
    finally:
        session.close()
        engine.dispose()


def test_preview_ids_are_account_scoped() -> None:
    engine, session, _execution, reductions = _setup()
    account_b = _submission_settings(oanda_practice_account_id="222-333-4444444-555")
    service_b = _service(settings=account_b)
    reductions_b = RiskReductionService(account_b, service_b, clock=lambda: NOW)
    try:
        preview = reductions.preview(
            session,
            _request("close_trade", target_id="broker-trade-1", units="500"),
        )
        with pytest.raises(PracticeOrderError, match="unavailable"):
            reductions_b.confirm(
                session,
                preview_id=preview.id,
                confirmation=preview.confirmation,
            )
    finally:
        session.close()
        engine.dispose()


def test_risk_reduction_request_rejects_missing_or_increasing_amounts() -> None:
    with pytest.raises(ValueError):
        _request("close_trade", target_id="broker-trade-1")
    with pytest.raises(ValueError):
        _request("close_trade", target_id="broker-trade-1", units="0")
    with pytest.raises(ValueError):
        _request("flatten", target_id="broker-trade-1")
