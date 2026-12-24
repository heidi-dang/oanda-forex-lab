"""Independent checks that simulated fills, trades, costs, balance, and NAV reconcile."""

from __future__ import annotations

from decimal import Decimal

from pydantic import BaseModel, ConfigDict

from backend.simulation.engine import SimulationResult

ZERO = Decimal("0")


class AccountingReconciliation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    expected_ending_balance: Decimal
    reported_ending_balance: Decimal
    balance_difference: Decimal
    expected_ending_nav: Decimal
    reported_ending_nav: Decimal
    nav_difference: Decimal
    gross_pnl_difference: Decimal
    commission_difference: Decimal
    financing_difference: Decimal
    slippage_difference: Decimal
    gap_stress_difference: Decimal
    passed: bool


def reconcile_simulation_accounting(result: SimulationResult) -> AccountingReconciliation:
    """Recompute ledger-facing totals from immutable fills/trades and the open position."""
    expected_gross_pnl = sum((trade.gross_pnl for trade in result.trades), ZERO)
    expected_commission = sum((fill.commission for fill in result.fills), ZERO)
    expected_financing = sum((trade.financing for trade in result.trades), ZERO)
    if result.open_position is not None:
        expected_financing += result.open_position.financing_paid
    expected_slippage = sum((fill.slippage_cost for fill in result.fills), ZERO)
    expected_gap_stress = sum((fill.gap_stress_cost for fill in result.fills), ZERO)
    expected_balance = (
        result.starting_balance + expected_gross_pnl - expected_commission - expected_financing
    )
    open_unrealized = (
        result.open_position.unrealized_pnl if result.open_position is not None else ZERO
    )
    expected_nav = expected_balance + open_unrealized
    differences = {
        "balance": expected_balance - result.ending_balance,
        "nav": expected_nav - result.ending_nav,
        "gross": expected_gross_pnl - result.gross_realized_pnl,
        "commission": expected_commission - result.commission_total,
        "financing": expected_financing - result.financing_total,
        "slippage": expected_slippage - result.slippage_cost_total,
        "gap_stress": expected_gap_stress - result.gap_stress_cost_total,
    }
    passed = all(difference == ZERO for difference in differences.values())
    if not passed:
        raise ValueError(f"Simulation accounting reconciliation failed: {differences}")
    return AccountingReconciliation(
        expected_ending_balance=expected_balance,
        reported_ending_balance=result.ending_balance,
        balance_difference=differences["balance"],
        expected_ending_nav=expected_nav,
        reported_ending_nav=result.ending_nav,
        nav_difference=differences["nav"],
        gross_pnl_difference=differences["gross"],
        commission_difference=differences["commission"],
        financing_difference=differences["financing"],
        slippage_difference=differences["slippage"],
        gap_stress_difference=differences["gap_stress"],
        passed=True,
    )
