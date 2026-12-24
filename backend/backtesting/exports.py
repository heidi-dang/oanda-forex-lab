"""Deterministic JSON and CSV evidence exports for offline backtest reports."""

from __future__ import annotations

import csv
import io
from decimal import Decimal

from pydantic import BaseModel, ConfigDict

from backend.backtesting.metrics import BacktestMetrics
from backend.backtesting.runner import BacktestCase, BacktestReport
from backend.simulation.engine import SimulationResult


class BacktestExport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    manifest_json: str
    metrics_csv: str
    trades_csv: str
    equity_curve_csv: str
    rejections_csv: str


def export_backtest_report(report: BacktestReport) -> BacktestExport:
    metrics_rows: list[dict[str, str]] = []
    trade_rows: list[dict[str, str]] = []
    equity_rows: list[dict[str, str]] = []
    rejection_rows: list[dict[str, str]] = []
    for split in report.split_reports:
        for case in split.cases:
            _append_case_rows(
                metrics_rows,
                trade_rows,
                equity_rows,
                rejection_rows,
                case,
                split_name=split.window.name,
            )
    for walk_forward in report.walk_forward_reports:
        _append_simulation_rows(
            metrics_rows,
            trade_rows,
            equity_rows,
            rejection_rows,
            split_name=walk_forward.window.name,
            scenario_name="base",
            result=walk_forward.strategy_result,
            metrics=walk_forward.strategy_metrics,
            is_baseline=False,
        )
        _append_simulation_rows(
            metrics_rows,
            trade_rows,
            equity_rows,
            rejection_rows,
            split_name=walk_forward.window.name,
            scenario_name="base",
            result=walk_forward.no_trade_result,
            metrics=walk_forward.no_trade_metrics,
            is_baseline=True,
        )
    return BacktestExport(
        manifest_json=report.manifest.model_dump_json(indent=2),
        metrics_csv=_csv_text(
            metrics_rows,
            (
                "split",
                "scenario",
                "baseline",
                "starting_balance",
                "ending_balance",
                "ending_nav",
                "net_pnl",
                "net_return_fraction",
                "trade_count",
                "wins",
                "losses",
                "expectancy_net_per_closed_trade",
                "gross_profit",
                "gross_loss",
                "gross_profit_factor",
                "net_profit",
                "net_loss",
                "net_profit_factor",
                "bootstrap_mean_net_trade_pnl_ci_95",
                "bootstrap_closed_trade_count",
                "trade_uncertainty_status",
                "daily_boundary_convention",
                "maximum_drawdown",
                "maximum_drawdown_fraction",
                "commission_cost",
                "spread_cost_estimate",
                "slippage_cost",
                "gap_stress_cost",
                "financing_cost",
                "data_gap_count",
                "scheduled_closure_count",
                "sample_status",
                "uncertainty_status",
            ),
        ),
        trades_csv=_csv_text(
            trade_rows,
            (
                "split",
                "scenario",
                "baseline",
                "instrument",
                "strategy_id",
                "strategy_version",
                "signed_units",
                "entry_time",
                "exit_time",
                "entry_price",
                "exit_price",
                "gross_pnl",
                "net_pnl",
                "exit_reason",
            ),
        ),
        equity_curve_csv=_csv_text(
            equity_rows,
            (
                "split",
                "scenario",
                "baseline",
                "time",
                "cash_balance",
                "nav",
                "high_water_nav",
                "drawdown",
                "gross_notional",
                "signed_units",
            ),
        ),
        rejections_csv=_csv_text(
            rejection_rows,
            ("split", "scenario", "baseline", "time", "strategy_id", "reason_codes"),
        ),
    )


def _append_case_rows(
    metrics_rows: list[dict[str, str]],
    trade_rows: list[dict[str, str]],
    equity_rows: list[dict[str, str]],
    rejection_rows: list[dict[str, str]],
    case: BacktestCase,
    *,
    split_name: str,
) -> None:
    scenario_name = case.scenario.name
    _append_simulation_rows(
        metrics_rows,
        trade_rows,
        equity_rows,
        rejection_rows,
        split_name=split_name,
        scenario_name=scenario_name,
        result=case.strategy_result,
        metrics=case.strategy_metrics,
        is_baseline=False,
    )
    _append_simulation_rows(
        metrics_rows,
        trade_rows,
        equity_rows,
        rejection_rows,
        split_name=split_name,
        scenario_name=scenario_name,
        result=case.no_trade_result,
        metrics=case.no_trade_metrics,
        is_baseline=True,
    )


def _append_simulation_rows(
    metrics_rows: list[dict[str, str]],
    trade_rows: list[dict[str, str]],
    equity_rows: list[dict[str, str]],
    rejection_rows: list[dict[str, str]],
    *,
    split_name: str,
    scenario_name: str,
    result: SimulationResult,
    metrics: BacktestMetrics,
    is_baseline: bool,
) -> None:
    metric_dict = metrics.model_dump(mode="json")
    baseline = "true" if is_baseline else "false"
    metrics_rows.append(
        {
            "split": split_name,
            "scenario": scenario_name,
            "baseline": baseline,
            **{
                key: _csv_value(metric_dict.get(key))
                for key in (
                    "starting_balance",
                    "ending_balance",
                    "ending_nav",
                    "net_pnl",
                    "net_return_fraction",
                    "trade_count",
                    "wins",
                    "losses",
                    "expectancy_net_per_closed_trade",
                    "gross_profit",
                    "gross_loss",
                    "gross_profit_factor",
                    "net_profit",
                    "net_loss",
                    "net_profit_factor",
                    "bootstrap_mean_net_trade_pnl_ci_95",
                    "bootstrap_closed_trade_count",
                    "trade_uncertainty_status",
                    "daily_boundary_convention",
                    "maximum_drawdown",
                    "maximum_drawdown_fraction",
                    "commission_cost",
                    "spread_cost_estimate",
                    "slippage_cost",
                    "gap_stress_cost",
                    "financing_cost",
                    "data_gap_count",
                    "scheduled_closure_count",
                    "sample_status",
                    "uncertainty_status",
                )
            },
        }
    )
    for trade in result.trades:
        trade_rows.append(
            {
                "split": split_name,
                "scenario": scenario_name,
                "baseline": baseline,
                "instrument": trade.instrument,
                "strategy_id": trade.strategy_id,
                "strategy_version": trade.strategy_version,
                "signed_units": str(trade.signed_units),
                "entry_time": trade.entry_time.isoformat(),
                "exit_time": trade.exit_time.isoformat(),
                "entry_price": str(trade.entry_price),
                "exit_price": str(trade.exit_price),
                "gross_pnl": str(trade.gross_pnl),
                "net_pnl": str(trade.net_pnl),
                "exit_reason": trade.exit_reason,
            }
        )
    running_high = result.starting_balance
    for snapshot in result.equity_curve:
        running_high = max(running_high, snapshot.nav)
        equity_rows.append(
            {
                "split": split_name,
                "scenario": scenario_name,
                "baseline": baseline,
                "time": snapshot.time.isoformat(),
                "cash_balance": str(snapshot.cash_balance),
                "nav": str(snapshot.nav),
                "high_water_nav": str(running_high),
                "drawdown": str(running_high - snapshot.nav),
                "gross_notional": str(snapshot.gross_notional),
                "signed_units": str(snapshot.signed_units),
            }
        )
    for rejection in result.rejected_signals:
        rejection_rows.append(
            {
                "split": split_name,
                "scenario": scenario_name,
                "baseline": baseline,
                "time": rejection.time.isoformat(),
                "strategy_id": rejection.strategy_id,
                "reason_codes": "|".join(rejection.reason_codes),
            }
        )


def _csv_text(rows: list[dict[str, str]], fieldnames: tuple[str, ...]) -> str:
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=fieldnames, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue()


def _csv_value(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return format(value, "f")
    return str(value)
