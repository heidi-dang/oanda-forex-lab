"""Offline regressions for the P0 audit counterexamples.

All fixtures are synthetic. No broker token, HTTP transport or order is used.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from backend.backtesting.accounting import reconcile_simulation_accounting
from backend.backtesting.runner import run_backtest
from backend.domain.signals import PortfolioView, Signal
from backend.market_data.schemas import Candle, CandleBatch
from backend.risk.engine import RiskPolicy, RiskReason
from backend.simulation.engine import (
    ConversionObservation,
    SimulationConfig,
    SimulationCosts,
    run_simulation,
)
from backend.strategies.baselines import NoTradeStrategy
from tests.phase2_helpers import make_batch as make_simple_batch
from tests.test_phase2_risk import NOW, make_context, make_engine
from tests.test_phase3_backtesting import make_batch, make_costs, make_request, make_spec


class ShortIntoSyntheticGap:
    strategy_id = "AUDIT_SHORT"
    strategy_version = "1.0.0"
    parameter_hash = "b" * 64

    def on_bar(self, batch: CandleBatch, portfolio: PortfolioView, *, as_of) -> Signal | None:
        if len(batch.candles) == 1 and portfolio.position_units == 0:
            return Signal(
                strategy_id=self.strategy_id,
                strategy_version=self.strategy_version,
                parameter_hash=self.parameter_hash,
                instrument=batch.instrument,
                bar_end_utc=as_of,
                side="SHORT",
                reason_codes=("SYNTHETIC_ENTRY",),
                stop_distance=Decimal("0.01"),
            )
        return None


class OneShotTinyMark:
    strategy_id = "TINY_MARK_AUDIT"
    strategy_version = "1.0.0"
    parameter_hash = "d" * 64
    history_lookback = 8

    def __init__(self, entry_at: datetime, instrument: str) -> None:
        self.entry_at = entry_at
        self.instrument = instrument

    def on_bar(
        self,
        batch: CandleBatch,
        portfolio: PortfolioView,
        *,
        as_of: datetime,
    ) -> Signal | None:
        if portfolio.position_units and portfolio.bars_held >= 1:
            return Signal(
                strategy_id=self.strategy_id,
                strategy_version=self.strategy_version,
                parameter_hash=self.parameter_hash,
                instrument=self.instrument,
                bar_end_utc=as_of,
                side="FLAT",
                reason_codes=("AUDIT_EXIT",),
            )
        if portfolio.position_units == 0 and as_of == self.entry_at:
            return Signal(
                strategy_id=self.strategy_id,
                strategy_version=self.strategy_version,
                parameter_hash=self.parameter_hash,
                instrument=self.instrument,
                bar_end_utc=as_of,
                side="LONG",
                reason_codes=("AUDIT_ENTRY",),
                stop_distance=Decimal("0.01"),
            )
        return None


class OneShotOpenPosition:
    strategy_id = "OPEN_POSITION_AUDIT"
    strategy_version = "1.0.0"
    parameter_hash = "e" * 64
    history_lookback = 8

    def __init__(self, entry_at: datetime, instrument: str) -> None:
        self.entry_at = entry_at
        self.instrument = instrument

    def on_bar(
        self,
        batch: CandleBatch,
        portfolio: PortfolioView,
        *,
        as_of: datetime,
    ) -> Signal | None:
        if portfolio.position_units or as_of != self.entry_at:
            return None
        return Signal(
            strategy_id=self.strategy_id,
            strategy_version=self.strategy_version,
            parameter_hash=self.parameter_hash,
            instrument=self.instrument,
            bar_end_utc=as_of,
            side="LONG",
            reason_codes=("AUDIT_ENTRY",),
            stop_distance=Decimal("0.01"),
        )


def test_independent_ledger_preserves_tiny_mark_next_to_large_cash() -> None:
    batch = make_simple_batch(["1.1", "1.1", "1.1001", "1.1002", "1.1003", "1.1004"])
    spec = make_spec().model_copy(
        update={
            "maximum_order_units": Decimal("10"),
            "maximum_position_size": Decimal("10"),
        }
    )
    observations = tuple(
        ConversionObservation(
            effective_at=candle.time,
            published_at=candle.time,
            rate=Decimal("0.6543210987654321098765432101")
            + Decimal(index) * Decimal("0.0000000000000000000000000003"),
            source_id="synthetic_asof_conversion",
        )
        for index, candle in enumerate(batch.candles)
    )
    costs = SimulationCosts(
        account_currency="USD",
        conversion_observations=observations,
        commission_per_unit=Decimal("0.00005"),
        slippage_price=Decimal("0.00001"),
        financing_per_unit_per_bar=Decimal("0"),
        conversion_stress_factor=Decimal("1.5"),
        assumption_label="Synthetic precision regression; not broker cost evidence.",
    )
    config = SimulationConfig(
        starting_balance=Decimal("1000000000000000000000000000"),
        market_tradeable=True,
        maximum_holding_bars=3,
        risk_policy=RiskPolicy(max_spread_by_instrument={"EUR_USD": Decimal("0.001")}),
    )
    result = run_simulation(
        batch,
        OneShotTinyMark(batch.candles[1].time + timedelta(minutes=15), batch.instrument),
        spec,
        costs,
        config,
    )

    assert len(result.trades) == 1
    assert any(snapshot.signed_units != 0 for snapshot in result.equity_curve)
    assert reconcile_simulation_accounting(result, batch, costs, spec).passed


def test_terminal_open_position_uses_verified_mark_not_nav_subtraction() -> None:
    batch = make_simple_batch(["1.1", "1.1", "1.1001", "1.1002", "1.1003", "1.1004"])
    spec = make_spec().model_copy(
        update={
            "maximum_order_units": Decimal("10"),
            "maximum_position_size": Decimal("10"),
        }
    )
    observations = tuple(
        ConversionObservation(
            effective_at=candle.time,
            published_at=candle.time,
            rate=Decimal("0.6543210987654321098765432101")
            + Decimal(index) * Decimal("0.0000000000000000000000000003"),
            source_id="synthetic_asof_conversion",
        )
        for index, candle in enumerate(batch.candles)
    )
    costs = SimulationCosts(
        account_currency="USD",
        conversion_observations=observations,
        commission_per_unit=Decimal("0.00005"),
        slippage_price=Decimal("0.00001"),
        financing_per_unit_per_bar=Decimal("0"),
        conversion_stress_factor=Decimal("1.5"),
        assumption_label="Synthetic terminal-mark precision regression only.",
    )
    config = SimulationConfig(
        starting_balance=Decimal("1000000000000000000000000000"),
        market_tradeable=True,
        maximum_holding_bars=100,
        risk_policy=RiskPolicy(max_spread_by_instrument={"EUR_USD": Decimal("0.001")}),
    )
    result = run_simulation(
        batch,
        OneShotOpenPosition(batch.candles[1].time + timedelta(minutes=15), batch.instrument),
        spec,
        costs,
        config,
    )

    assert result.open_position is not None
    assert result.open_position.unrealized_pnl != result.ending_nav - result.ending_balance
    assert reconcile_simulation_accounting(result, batch, costs, spec).passed


def test_holdout_never_enters_walk_forward_results() -> None:
    result = run_backtest(
        make_batch(300),
        NoTradeStrategy(),
        make_spec(),
        make_costs(),
        make_request(),
    )
    cutoff = result.chronological_splits.holdout.start_index
    assert result.holdout_disclosure == "sealed"
    assert result.walk_forward_reports
    assert all(
        window.window.evaluation_end_index <= cutoff for window in result.walk_forward_reports
    )
    assert all(not case.visible for case in result.split_reports if case.window.name == "holdout")


def test_insolvent_short_gap_settled_and_accounted_for() -> None:
    costs = SimulationCosts(
        account_currency="USD",
        quote_to_account_rate=Decimal("1"),
        commission_per_unit=Decimal("0"),
        slippage_price=Decimal("0"),
        financing_per_unit_per_bar=Decimal("0"),
        assumption_label="Synthetic extreme-gap regression only.",
    )
    config = SimulationConfig(
        starting_balance=Decimal("1000"),
        market_tradeable=True,
        risk_policy=RiskPolicy(max_spread_by_instrument={"EUR_USD": Decimal("0.0003")}),
    )
    batch = make_simple_batch(["1.1", "1.1", "10", "10"])
    result = run_simulation(
        batch,
        ShortIntoSyntheticGap(),
        make_spec(),
        costs,
        config,
    )
    assert len(result.trades) == 1
    assert result.trades[0].exit_reason == "STOP_LOSS"
    assert result.ending_nav < Decimal("0")
    assert result.equity_curve[-1].nav == result.ending_nav
    assert result.ending_nav_time == batch.candles[2].time + timedelta(minutes=15)
    assert len(result.equity_curve) == 3
    assert reconcile_simulation_accounting(result, batch, costs, make_spec()).passed
    assert result.open_position is None
    corrupted_trade = result.trades[0].model_copy(
        update={"gross_pnl": result.trades[0].gross_pnl + Decimal("1")}
    )
    corrupted_result = result.model_copy(update={"trades": (corrupted_trade,)})
    with pytest.raises(ValueError, match="trade P&L"):
        reconcile_simulation_accounting(corrupted_result, batch, costs, make_spec())
    corrupted_fill = result.fills[0].model_copy(
        update={"raw_price": result.fills[0].raw_price + Decimal("0.0001")}
    )
    with pytest.raises(ValueError, match="fill"):
        reconcile_simulation_accounting(
            result.model_copy(update={"fills": (corrupted_fill, *result.fills[1:])}),
            batch,
            costs,
            make_spec(),
        )
    incomplete_curve = (result.equity_curve[0], result.equity_curve[-1])
    with pytest.raises(ValueError, match="missing a complete-bar"):
        reconcile_simulation_accounting(
            result.model_copy(update={"equity_curve": incomplete_curve}),
            batch,
            costs,
            make_spec(),
        )


def test_reserved_exposure_counts_against_remaining_daily_loss() -> None:
    context = make_context(
        nav=Decimal("9901"),
        open_and_reserved_stop_risk=Decimal("2"),
    )
    decision = make_engine().evaluate(context)
    assert not decision.approved
    assert decision.signed_units == Decimal("0")


def test_future_and_expired_signals_are_rejected() -> None:
    context = make_context()
    future = context.signal.model_copy(update={"bar_end_utc": NOW + timedelta(minutes=15)})
    expired = context.signal.model_copy(update={"bar_end_utc": NOW - timedelta(hours=2)})
    future_decision = make_engine().evaluate(context.model_copy(update={"signal": future}))
    expired_decision = make_engine().evaluate(context.model_copy(update={"signal": expired}))
    assert RiskReason.CLOCK_SKEW in future_decision.reason_codes
    assert RiskReason.STALE_SIGNAL in expired_decision.reason_codes


def test_forged_candle_hash_and_crossed_quotes_are_rejected() -> None:
    batch = make_simple_batch(["1.1", "1.1", "1.1"])
    corrupted = batch.model_dump()
    corrupted["dataset_hash"] = "f" * 64
    with pytest.raises(ValidationError):
        CandleBatch.model_validate(corrupted)

    candle = batch.candles[0]
    with pytest.raises(ValidationError):
        Candle(
            time=candle.time,
            bid=candle.ask,
            ask=candle.bid,
            mid=candle.mid,
            volume=candle.volume,
            complete=True,
        )


def test_historical_research_rejects_incomplete_mba_candles() -> None:
    batch = make_batch(120)
    partial_candles = tuple(candle.model_copy(update={"bid": None}) for candle in batch.candles)
    partial = CandleBatch.build(
        instrument=batch.instrument,
        granularity=batch.granularity,
        source=batch.source,
        candles=partial_candles,
    )
    with pytest.raises(ValueError, match="complete MBA"):
        run_backtest(
            partial,
            NoTradeStrategy(),
            make_spec(),
            make_costs(),
            make_request(),
        )


def test_request_validation_never_echoes_password_payload(caplog: pytest.LogCaptureFixture) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from pydantic import BaseModel, SecretStr
    from pydantic import Field as PydanticField

    from backend.api.auth import LoginInput
    from backend.core.config import Settings
    from backend.main import create_app

    class NestedSecret(BaseModel):
        password: SecretStr = PydanticField(max_length=4)

    class NestedInput(BaseModel):
        nested: NestedSecret

    app: FastAPI = create_app(Settings(_env_file=None, app_env="test"))

    @app.post("/audit-only/validation")
    def invalid_secret_probe(payload: LoginInput) -> dict[str, bool]:
        return {"accepted": bool(payload.password.get_secret_value())}

    @app.post("/audit-only/nested-validation")
    def invalid_nested_secret_probe(_payload: NestedInput) -> dict[str, bool]:
        return {"accepted": True}

    sentinel = "AUDIT-SYNTHETIC-NOT-A-CREDENTIAL-" + "x" * 1100
    with TestClient(app) as client:
        response = client.post("/audit-only/validation", json={"password": sentinel})
        nested = client.post(
            "/audit-only/nested-validation",
            json={"nested": {"password": "NESTED-SYNTHETIC-SECRET"}},
        )
    assert response.status_code == 422
    assert sentinel not in response.text
    assert "password" not in response.text.lower()
    assert response.json() == {
        "code": "invalid_request",
        "message": "Invalid request payload",
        "requestId": response.headers["x-request-id"],
    }
    assert response.headers["cache-control"] == "no-store"
    assert sentinel not in caplog.text
    assert nested.status_code == 422
    assert "NESTED-SYNTHETIC-SECRET" not in nested.text
    assert "NESTED-SYNTHETIC-SECRET" not in str(nested.headers)
    assert "NESTED-SYNTHETIC-SECRET" not in caplog.text


def test_unhandled_exceptions_are_sanitized_without_traceback_payloads(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from fastapi.testclient import TestClient

    from backend.core.config import Settings
    from backend.main import create_app

    app = create_app(Settings(_env_file=None, app_env="test"))
    sentinel = "SYNTHETIC-UNHANDLED-SECRET"

    @app.get("/audit-only/raise")
    def raise_sensitive_error() -> None:
        raise RuntimeError(sentinel)

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/audit-only/raise")

    assert response.status_code == 500
    assert sentinel not in response.text
    assert sentinel not in str(response.headers)
    assert sentinel not in caplog.text
    assert response.json()["code"] == "internal_error"
    assert response.json()["requestId"] == response.headers["x-request-id"]


def test_global_body_limit_returns_a_correlated_sanitized_error() -> None:
    from fastapi.testclient import TestClient

    from backend.core.config import Settings
    from backend.core.http_middleware import MAX_REQUEST_BODY_BYTES
    from backend.main import create_app

    app = create_app(Settings(_env_file=None, app_env="test"))
    sentinel = "OVERSIZED-SYNTHETIC-BODY"
    with TestClient(app) as client:
        response = client.post(
            "/audit-only/oversize",
            content=sentinel + ("x" * MAX_REQUEST_BODY_BYTES),
            headers={"content-type": "text/plain"},
        )
    assert response.status_code == 413
    assert sentinel not in response.text
    assert response.json()["code"] == "request_too_large"
    assert response.json()["requestId"] == response.headers["x-request-id"]
    assert response.headers["cache-control"] == "no-store"
