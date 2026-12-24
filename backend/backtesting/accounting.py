"""Independent replay of synthetic fills, trades and terminal valuation.

This verifies arithmetic and consistency against the simulator's recorded raw
fills, instrument conversion and terminal executable mark. It is not a proof
that historical market observations or financing assumptions were accurate.
"""
from __future__ import annotations

from collections import Counter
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
    """Reconstruct realised P&L from prices and units, not gross_pnl fields.

    Each simulated opening fill must be matched once to either a closed trade
    or the final open position. Each closing fill must match one closed trade.
    This simulator does not model partial fills or multiple open lots.
    """
    conversion = result.quote_to_account_rate
    if not conversion.is_finite() or conversion <= ZERO:
        raise ValueError("Invalid terminal quote-to-account conversion")

    unmatched_fills = Counter(
        (fill.time, fill.signed_units, fill.price, fill.commission)
        for fill in result.fills
    )

    def consume_fill(time: object, units: Decimal, price: Decimal, fee: Decimal) -> None:
        key = (time, units, price, fee)
        if unmatched_fills[key] <= 0:
            raise ValueError("Simulation ledger contains a missing or mismatched fill")
        unmatched_fills[key] -= 1

    expected_gross_pnl = ZERO
    expected_financing = ZERO
    for trade in result.trades:
        if trade.signed_units == ZERO or trade.exit_time < trade.entry_time:
            raise ValueError("Simulation trade has invalid quantity or chronology")
        if trade.entry_price <= ZERO or trade.exit_price <= ZERO:
            raise ValueError("Simulation trade price must be positive")
        consume_fill(
            trade.entry_time, trade.signed_units, trade.entry_price, trade.entry_commission
        )
        consume_fill(
            trade.exit_time, -trade.signed_units, trade.exit_price, trade.exit_commission
        )
        recomputed_gross = (
            trade.signed_units * (trade.exit_price - trade.entry_price) * conversion
        )
        recomputed_net = (
            recomputed_gross - trade.entry_commission - trade.exit_commission
            - trade.financing
        )
        if trade.gross_pnl != recomputed_gross or trade.net_pnl != recomputed_net:
            raise ValueError("Simulation trade P&L does not match signed fill arithmetic")
        expected_gross_pnl += recomputed_gross
        expected_financing += trade.financing

    open_unrealized = ZERO
    if result.open_position is not None:
        position = result.open_position
        if position.signed_units == ZERO or position.mark_price <= ZERO:
            raise ValueError("Simulation open position has invalid quantity or mark")
        consume_fill(
            position.entry_time,
            position.signed_units,
            position.entry_price,
            position.entry_commission,
        )
        open_unrealized = (
            position.signed_units * (position.mark_price - position.entry_price) * conversion
        )
        if open_unrealized != position.unrealized_pnl:
            raise ValueError("Simulation open P&L differs from executable terminal mark")
        expected_financing += position.financing_paid

    if any(count != 0 for count in unmatched_fills.values()):
        raise ValueError("Simulation ledger contains unmatched or duplicate fills")

    expected_commission = sum((fill.commission for fill in result.fills), ZERO)
    expected_slippage = sum((fill.slippage_cost for fill in result.fills), ZERO)
    expected_gap_stress = sum((fill.gap_stress_cost for fill in result.fills), ZERO)
    expected_balance = (
        result.starting_balance + expected_gross_pnl
        - expected_commission - expected_financing
    )
    expected_nav = expected_balance + open_unrealized

    if result.equity_curve:
        last = result.equity_curve[-1]
        if (
            last.nav != expected_nav
            or last.cash_balance != expected_balance
            or last.unrealized_pnl != open_unrealized
            or last.time != result.ending_nav_time
        ):
            raise ValueError("Terminal equity snapshot is inconsistent with fill ledger")
    elif result.fills or result.trades or result.open_position is not None:
        raise ValueError("A traded simulation has no terminal equity snapshot")

    differences = {
        "balance": expected_balance - result.ending_balance,
        "nav": expected_nav - result.ending_nav,
        "gross": expected_gross_pnl - result.gross_realized_pnl,
        "commission": expected_commission - result.commission_total,
        "financing": expected_financing - result.financing_total,
        "slippage": expected_slippage - result.slippage_cost_total,
        "gap_stress": expected_gap_stress - result.gap_stress_cost_total,
    }
    if any(value != ZERO for value in differences.values()):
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
