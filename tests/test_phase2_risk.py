from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from backend.domain.signals import Signal
from backend.risk.context import RiskSnapshotSource, build_authoritative_practice_context
from backend.risk.engine import RiskContext, RiskEngine, RiskPolicy, RiskReason

NOW = datetime(2026, 1, 5, 1, 0, tzinfo=UTC)


def make_signal(
    side: str = "LONG",
    *,
    stop_distance: Decimal | None = Decimal("0.001"),
) -> Signal:
    return Signal(
        strategy_id="TEST",
        strategy_version="1.0.0",
        parameter_hash="a" * 64,
        instrument="EUR_USD",
        bar_end_utc=NOW,
        side=side,  # type: ignore[arg-type]
        reason_codes=("TEST_SIGNAL",),
        stop_distance=stop_distance,
    )


def make_context(**updates: object) -> RiskContext:
    values: dict[str, object] = {
        "signal": make_signal(),
        "execution_mode": "simulation",
        "paused": False,
        "now": NOW,
        "quote_time": NOW,
        "nav": Decimal("10000"),
        "day_start_nav": Decimal("10000"),
        "high_water_nav_adjusted": Decimal("10000"),
        "open_and_reserved_stop_risk": Decimal("0"),
        "gross_notional": Decimal("0"),
        "open_positions": 0,
        "order_attempts_today": 0,
        "consecutive_losses": 0,
        "price": Decimal("1.1002"),
        "spread": Decimal("0.0002"),
        "quote_to_account_rate": Decimal("1"),
        "additional_cost_per_unit": Decimal("0.0001"),
        "notional_per_unit_account": Decimal("1.1002"),
        "margin_per_unit_account": Decimal("0.05501"),
        "current_margin": Decimal("0"),
        "minimum_trade_size": Decimal("1"),
        "trade_units_precision": 0,
        "market_tradeable": True,
        "stream_healthy": True,
        "database_available": True,
        "data_gap": False,
        "duplicate": False,
        "instrument_allowed": True,
        "strategy_conflict": False,
        "unresolved_order": False,
        "account_matches": True,
    }
    values.update(updates)
    return RiskContext(**values)


def make_engine() -> RiskEngine:
    return RiskEngine(RiskPolicy(max_spread_by_instrument={"EUR_USD": Decimal("0.0003")}))


def make_authoritative_context(
    context: RiskContext,
    *,
    now: datetime = NOW,
    control_state: str = "armed",
    scope_hash: str = "a" * 64,
    account_hash: str = "b" * 64,
    expected_scope_hash: str | None = None,
    expected_account_hash: str | None = None,
    reconciliation_at: datetime = NOW,
    strategy_frozen: bool = True,
    risk_policy_approved: bool = True,
    g1_passed: bool = True,
    g2_passed: bool = True,
) -> RiskContext:
    policy = make_engine().policy
    snapshot = RiskSnapshotSource(
        snapshot_id="snapshot-synthetic-1",
        scope_hash=scope_hash,
        account_hash=account_hash,
        captured_at=NOW,
        reconciled_at=reconciliation_at,
        control_generation=7,
        control_state=control_state,  # type: ignore[arg-type]
        submission_authorized=True,
        approved_instrument=context.signal.instrument,
        strategy_id=context.signal.strategy_id,
        strategy_version=context.signal.strategy_version,
        parameter_hash=context.signal.parameter_hash,
        risk_policy_hash=policy.policy_hash,
        strategy_frozen=strategy_frozen,
        risk_policy_approved=risk_policy_approved,
        g1_passed=g1_passed,
        g1_evidence_hash="1" * 64 if g1_passed else None,
        g2_passed=g2_passed,
        g2_evidence_hash="2" * 64 if g2_passed else None,
        context_inputs=context,
    )
    return build_authoritative_practice_context(
        snapshot,
        signal=context.signal,
        expected_scope_hash=expected_scope_hash or scope_hash,
        expected_account_hash=expected_account_hash or account_hash,
        policy=policy,
        now=now,
    )


def test_approved_long_and_short_sizes_round_down_within_all_caps() -> None:
    engine = make_engine()

    long_decision = engine.evaluate(make_context())
    short_decision = engine.evaluate(make_context(signal=make_signal("SHORT")))

    assert long_decision.approved is True
    assert long_decision.signed_units == Decimal("9089")
    assert long_decision.estimated_total_loss <= long_decision.allowed_loss_budget
    assert short_decision.approved is True
    assert short_decision.signed_units == Decimal("-9089")
    assert long_decision.policy_hash == short_decision.policy_hash


def test_fractional_trade_units_round_down_not_up() -> None:
    context = make_context(
        nav=Decimal("100"),
        day_start_nav=Decimal("100"),
        high_water_nav_adjusted=Decimal("100"),
        price=Decimal("1"),
        spread=Decimal("0.0001"),
        quote_to_account_rate=Decimal("1"),
        additional_cost_per_unit=Decimal("0.00001"),
        notional_per_unit_account=Decimal("1"),
        margin_per_unit_account=Decimal("0.05"),
        minimum_trade_size=Decimal("0.01"),
        trade_units_precision=2,
    )
    decision = make_engine().evaluate(context)

    assert decision.approved is True
    assert decision.signed_units == decision.signed_units.quantize(Decimal("0.01"))
    assert decision.estimated_total_loss <= decision.allowed_loss_budget
    assert decision.signed_units * Decimal("0.00101") <= Decimal("0.25")


@pytest.mark.parametrize(
    ("update", "expected"),
    [
        ({"paused": True}, RiskReason.PAUSED),
        ({"execution_mode": "practice"}, RiskReason.MODE_DENIED),
        ({"signal": make_signal(stop_distance=None)}, RiskReason.NO_STOP),
        ({"quote_time": None}, RiskReason.STALE_QUOTE),
        ({"quote_time": NOW + timedelta(seconds=1)}, RiskReason.CLOCK_SKEW),
        ({"now": NOW + timedelta(seconds=11)}, RiskReason.STALE_QUOTE),
        ({"data_gap": True}, RiskReason.DATA_GAP),
        (
            {"signal": make_signal().model_copy(update={"data_quality": "degraded"})},
            RiskReason.DATA_GAP,
        ),
        ({"duplicate": True}, RiskReason.DUPLICATE),
        ({"market_tradeable": False}, RiskReason.MARKET_CLOSED),
        ({"stream_healthy": False}, RiskReason.STREAM_LOST),
        ({"database_available": False}, RiskReason.DB_UNAVAILABLE),
        ({"account_matches": False}, RiskReason.ACCOUNT_MISMATCH),
        ({"instrument_allowed": False}, RiskReason.INSTRUMENT_DENIED),
        ({"strategy_conflict": True}, RiskReason.STRATEGY_CONFLICT),
        ({"unresolved_order": True}, RiskReason.UNKNOWN_ORDER),
        ({"consecutive_losses": 3}, RiskReason.CONSECUTIVE_LOSSES),
        ({"order_attempts_today": 5}, RiskReason.EXPOSURE_LIMIT),
        ({"open_positions": 1}, RiskReason.EXPOSURE_LIMIT),
        ({"spread": Decimal("0.0004")}, RiskReason.SPREAD_LIMIT),
        ({"quote_to_account_rate": None}, RiskReason.NO_CONVERSION),
        ({"margin_per_unit_account": None}, RiskReason.MARGIN_LIMIT),
    ],
)
def test_missing_or_unsafe_inputs_fail_closed(
    update: dict[str, object], expected: RiskReason
) -> None:
    decision = make_engine().evaluate(make_context(**update))

    assert decision.approved is False
    assert expected in decision.reason_codes
    assert decision.signed_units == Decimal("0")


def test_daily_loss_and_drawdown_caps_use_adjusted_accounting() -> None:
    engine = make_engine()
    daily_stop = engine.evaluate(
        make_context(nav=Decimal("9900"), daily_external_flows=Decimal("0"))
    )
    adjusted_deposit = engine.evaluate(
        make_context(nav=Decimal("10050"), daily_external_flows=Decimal("100"))
    )
    drawdown_stop = engine.evaluate(
        make_context(
            nav=Decimal("9500"),
            day_start_nav=Decimal("9500"),
            high_water_nav_adjusted=Decimal("10000"),
        )
    )

    assert RiskReason.DAILY_LOSS in daily_stop.reason_codes
    assert adjusted_deposit.approved is True
    assert RiskReason.DRAWDOWN in drawdown_stop.reason_codes


def test_audit_counterexample_daily_loss_and_future_signal_fail_closed() -> None:
    engine = make_engine()
    over_daily_cap = engine.evaluate(
        make_context(nav=Decimal("9898.0001"), day_start_nav=Decimal("10000"))
    )
    future_signal = make_signal().model_copy(update={"bar_end_utc": NOW + timedelta(minutes=15)})
    future = engine.evaluate(make_context(signal=future_signal))

    assert over_daily_cap.approved is False
    assert RiskReason.DAILY_LOSS in over_daily_cap.reason_codes
    assert future.approved is False
    assert RiskReason.CLOCK_SKEW in future.reason_codes


def test_approved_loss_never_exceeds_remaining_aggregate_daily_or_drawdown_caps() -> None:
    for nav, start_nav, high_water, reserved in (
        ("10000", "10000", "10000", "10"),
        ("9900", "10000", "10000", "5"),
        ("9800", "9800", "10000", "20"),
    ):
        context = make_context(
            nav=Decimal(nav),
            day_start_nav=Decimal(start_nav),
            high_water_nav_adjusted=Decimal(high_water),
            open_and_reserved_stop_risk=Decimal(reserved),
        )
        decision = make_engine().evaluate(context)
        if decision.approved:
            daily_loss = max(Decimal("0"), Decimal(start_nav) - Decimal(nav))
            drawdown = max(Decimal("0"), Decimal(high_water) - Decimal(nav))
            assert decision.estimated_total_loss <= decision.allowed_loss_budget
            assert decision.allowed_loss_budget <= Decimal(nav) * Decimal("0.0025")
            assert decision.allowed_loss_budget <= (
                Decimal(nav) * Decimal("0.005") - Decimal(reserved)
            )
            assert decision.allowed_loss_budget <= (
                Decimal(start_nav) * Decimal("0.01") - daily_loss - Decimal(reserved)
            )
            assert decision.allowed_loss_budget <= (
                Decimal(high_water) * Decimal("0.05") - drawdown - Decimal(reserved)
            )


def test_notional_margin_and_minimum_size_caps_block_unsafe_units() -> None:
    engine = make_engine()
    notional_limit = engine.evaluate(make_context(gross_notional=Decimal("9999.90")))
    margin_limit = engine.evaluate(make_context(current_margin=Decimal("1999.99")))
    minimum_size = engine.evaluate(
        make_context(
            signal=make_signal(stop_distance=Decimal("0.01")),
            minimum_trade_size=Decimal("3000"),
            trade_units_precision=0,
        )
    )

    assert RiskReason.EXPOSURE_LIMIT in notional_limit.reason_codes
    assert RiskReason.MARGIN_LIMIT in margin_limit.reason_codes
    assert RiskReason.MIN_SIZE in minimum_size.reason_codes


def test_required_spread_calibration_fails_closed_when_absent() -> None:
    decision = RiskEngine().evaluate(make_context())

    assert decision.approved is False
    assert decision.reason_codes == (RiskReason.SPREAD_LIMIT,)


def test_risk_reducing_exit_is_allowed_while_paused_without_entry_dependencies() -> None:
    context = make_context(
        signal=make_signal("FLAT", stop_distance=None),
        current_position_units=Decimal("150"),
        current_position_instrument="EUR_USD",
        paused=True,
        quote_time=None,
        market_tradeable=False,
        stream_healthy=False,
        database_available=False,
        account_matches=False,
    )
    decision = make_engine().evaluate(context)

    assert decision.approved is True
    assert decision.action == "REDUCE"
    assert decision.reason_codes == (RiskReason.RISK_REDUCING_EXIT,)
    assert decision.signed_units == Decimal("-150")

    no_position = make_engine().evaluate(
        make_context(signal=make_signal("FLAT", stop_distance=None))
    )
    assert no_position.approved is False
    assert RiskReason.STRATEGY_CONFLICT in no_position.reason_codes

    wrong_instrument = make_engine().evaluate(
        make_context(
            signal=make_signal("FLAT", stop_distance=None),
            current_position_units=Decimal("150"),
            current_position_instrument="AUD_USD",
        )
    )
    assert wrong_instrument.approved is False
    assert RiskReason.STRATEGY_CONFLICT in wrong_instrument.reason_codes


def test_entry_is_rejected_when_the_authoritative_position_is_nonzero() -> None:
    decision = make_engine().evaluate(make_context(current_position_units=Decimal("-100")))

    assert decision.approved is False
    assert RiskReason.STRATEGY_CONFLICT in decision.reason_codes


def test_local_research_context_does_not_bypass_practice_mode_denial() -> None:
    context = make_context(
        execution_mode="practice",
        local_research_run=True,
        database_available=False,
        stream_healthy=False,
    )
    decision = make_engine().evaluate(context)

    assert decision.approved is False
    assert set(decision.reason_codes) == {
        RiskReason.MODE_DENIED,
        RiskReason.G1_NOT_PASSED,
        RiskReason.G2_NOT_PASSED,
    }


def test_practice_risk_requires_an_explicit_positive_adverse_price_delta() -> None:
    authorized = make_authoritative_context(make_context())
    decision = make_engine().evaluate(authorized)
    assert decision.approved is False
    assert decision.reason_codes == (RiskReason.INVALID_SIZE,)

    bounded = make_authoritative_context(make_context(max_adverse_price_delta=Decimal("0.0002")))
    assert make_engine().evaluate(bounded).approved is True


def test_authoritative_snapshot_binds_scope_strategy_policy_and_freshness() -> None:
    base = make_context(max_adverse_price_delta=Decimal("0.0002"))
    valid = make_authoritative_context(base)
    assert valid.risk_snapshot_hash is not None
    assert valid.account_matches is True
    assert valid.control_generation == 7
    assert make_engine().evaluate(valid).approved is True

    wrong_scope = make_authoritative_context(
        base,
        expected_scope_hash="c" * 64,
    )
    assert RiskReason.ACCOUNT_MISMATCH in make_engine().evaluate(wrong_scope).reason_codes

    stale = make_authoritative_context(base, now=NOW + timedelta(seconds=16))
    assert RiskReason.STALE_RECONCILIATION in make_engine().evaluate(stale).reason_codes


def test_authoritative_snapshot_blocks_changed_strategy_parameters() -> None:
    base = make_context(max_adverse_price_delta=Decimal("0.0002"))
    snapshot = RiskSnapshotSource(
        snapshot_id="snapshot-synthetic-2",
        scope_hash="a" * 64,
        account_hash="b" * 64,
        captured_at=NOW,
        reconciled_at=NOW,
        control_generation=1,
        control_state="armed",
        submission_authorized=True,
        approved_instrument="EUR_USD",
        strategy_id="TEST",
        strategy_version="1.0.0",
        parameter_hash="c" * 64,
        risk_policy_hash=make_engine().policy.policy_hash,
        strategy_frozen=True,
        risk_policy_approved=True,
        g1_passed=True,
        g1_evidence_hash="1" * 64,
        g2_passed=True,
        g2_evidence_hash="2" * 64,
        context_inputs=base,
    )
    context = build_authoritative_practice_context(
        snapshot,
        signal=base.signal,
        expected_scope_hash="a" * 64,
        expected_account_hash="b" * 64,
        policy=make_engine().policy,
        now=NOW,
    )

    assert RiskReason.STRATEGY_CONFLICT in make_engine().evaluate(context).reason_codes


@pytest.mark.parametrize("approval_flag", ("strategy_frozen", "risk_policy_approved"))
def test_authoritative_snapshot_requires_frozen_strategy_and_approved_policy(
    approval_flag: str,
) -> None:
    base = make_context(max_adverse_price_delta=Decimal("0.0002"))
    context = make_authoritative_context(base, **{approval_flag: False})

    assert RiskReason.STRATEGY_CONFLICT in make_engine().evaluate(context).reason_codes


@pytest.mark.parametrize(
    ("gate_flag", "expected_reason"),
    (
        ("g1_passed", RiskReason.G1_NOT_PASSED),
        ("g2_passed", RiskReason.G2_NOT_PASSED),
    ),
)
def test_practice_risk_requires_both_research_gates(
    gate_flag: str,
    expected_reason: RiskReason,
) -> None:
    base = make_context(max_adverse_price_delta=Decimal("0.0002"))
    context = make_authoritative_context(base, **{gate_flag: False})

    decision = make_engine().evaluate(context)

    assert decision.approved is False
    assert expected_reason in decision.reason_codes


def test_policy_caps_cannot_be_increased_above_plan_limits() -> None:
    with pytest.raises(ValidationError):
        RiskPolicy(max_trade_risk_fraction=Decimal("0.01"))


def test_risk_policy_spread_limits_are_immutable_and_hash_order_independent() -> None:
    first = RiskPolicy(
        max_spread_by_instrument={
            "EUR_USD": Decimal("0.0003"),
            "AUD_USD": Decimal("0.0004"),
        }
    )
    second = RiskPolicy(
        max_spread_by_instrument={
            "AUD_USD": Decimal("0.0004"),
            "EUR_USD": Decimal("0.0003"),
        }
    )

    assert first.max_spread_by_instrument == (
        ("AUD_USD", Decimal("0.0004")),
        ("EUR_USD", Decimal("0.0003")),
    )
    assert first.policy_hash == second.policy_hash
    with pytest.raises(ValidationError):
        RiskPolicy(max_spread_by_instrument={"EUR_USD": Decimal("0")})


def test_risk_policy_accepts_immutable_pairs_and_rejects_malformed_limits() -> None:
    assert RiskPolicy(max_spread_by_instrument=None).max_spread_by_instrument == ()
    assert RiskPolicy(max_spread_by_instrument=(("EUR_USD", Decimal("0.0003")),)).spread_limit(
        "EUR_USD"
    ) == Decimal("0.0003")
    with pytest.raises(ValidationError):
        RiskPolicy(max_spread_by_instrument="invalid")
    with pytest.raises(ValidationError):
        RiskPolicy(max_spread_by_instrument=(("EUR_USD",),))
    with pytest.raises(ValidationError):
        RiskPolicy(
            max_spread_by_instrument=(
                ("EUR_USD", Decimal("0.0003")),
                ("EUR_USD", Decimal("0.0004")),
            )
        )


def test_risk_context_rejects_negative_counters_and_sizing_inputs() -> None:
    for override in (
        {"open_positions": -1},
        {"order_attempts_today": -1},
        {"consecutive_losses": -1},
        {"trade_units_precision": -1},
    ):
        with pytest.raises(ValidationError):
            make_context(**override)

    engine = make_engine()
    reserved_risk = engine.evaluate(make_context(open_and_reserved_stop_risk=Decimal("-1")))
    negative_margin = engine.evaluate(make_context(current_margin=Decimal("-1")))
    negative_cost = engine.evaluate(make_context(additional_cost_per_unit=Decimal("-0.1")))
    excessive_precision = engine.evaluate(make_context(trade_units_precision=9))
    exhausted_aggregate_budget = engine.evaluate(
        make_context(open_and_reserved_stop_risk=Decimal("50"))
    )

    assert RiskReason.INVALID_SIZE in reserved_risk.reason_codes
    assert RiskReason.MARGIN_LIMIT in negative_margin.reason_codes
    assert RiskReason.INVALID_SIZE in negative_cost.reason_codes
    assert RiskReason.INVALID_SIZE in excessive_precision.reason_codes
    assert RiskReason.EXPOSURE_LIMIT in exhausted_aggregate_budget.reason_codes


def test_long_stop_cannot_be_at_or_below_zero_price() -> None:
    decision = make_engine().evaluate(
        make_context(
            price=Decimal("0.001"),
            signal=make_signal(stop_distance=Decimal("0.001")),
        )
    )

    assert decision.approved is False
    assert decision.reason_codes == (RiskReason.INVALID_SIZE,)


def test_risk_context_defaults_fail_closed_for_new_exposure() -> None:
    decision = RiskEngine().evaluate(RiskContext(signal=make_signal(), now=NOW))

    assert decision.approved is False
    assert RiskReason.PAUSED in decision.reason_codes
    assert RiskReason.DATA_GAP in decision.reason_codes
    assert RiskReason.INSTRUMENT_DENIED in decision.reason_codes
    assert decision.signed_units == Decimal("0")
