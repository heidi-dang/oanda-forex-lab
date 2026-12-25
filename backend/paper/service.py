"""Durable local-paper replay services with no broker integrations."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha256
from uuid import NAMESPACE_URL, uuid4, uuid5

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.backtesting.runner import BacktestCase, BacktestReport
from backend.simulation.engine import EquitySnapshot, SimulatedPosition
from backend.storage.models import (
    PaperAuditEventRecord,
    PaperEquitySnapshotRecord,
    PaperLedgerEventRecord,
    PaperPortfolioRecord,
    PaperPositionLotRecord,
    PaperRiskDecisionRecord,
    ResearchExperimentRecord,
    ResearchJobRecord,
    ResearchReportRecord,
    RiskPolicyVersionRecord,
    StrategyVersionRecord,
)

REPLAY_SOURCE = "backtest_report_replay"
REPLAY_BATCH_SIZE = 100


class PaperStateError(ValueError):
    """A paper replay request does not match its immutable source artifact."""


class PaperNotFound(PaperStateError):
    """The owner-scoped source report or portfolio is not available."""


class PaperConflict(PaperStateError):
    """A portfolio state or owner-scoped identity conflicts with the request."""


@dataclass(frozen=True)
class PaperReplayEvent:
    source_event_id: str
    event_type: str
    observed_at: datetime
    instrument: str | None = None
    signed_units: Decimal | None = None
    price: Decimal | None = None
    fee: Decimal | None = None
    financing: Decimal | None = None
    intent_id: str | None = None
    risk_decision: tuple[str, tuple[str, ...], Decimal] | None = None
    equity_snapshot: EquitySnapshot | None = None


@dataclass(frozen=True)
class PaperReplayPlan:
    events: tuple[PaperReplayEvent, ...]
    final_position: SimulatedPosition | None
    instrument: str
    margin_rate: Decimal


def create_paper_portfolio(
    db: Session,
    *,
    owner_key: str,
    name: str,
    report_id: str,
    window_name: str,
    scenario_name: str,
    request_id: str | None = None,
) -> PaperPortfolioRecord:
    name = name.strip()
    if not name:
        raise PaperStateError("Portfolio name is required")
    case_key = f"{window_name}:{scenario_name}"
    report_row, report = _owned_report(db, owner_key=owner_key, report_id=report_id)
    plan = _build_plan(report_row, report, case_key)
    job = db.scalar(
        select(ResearchJobRecord).where(
            ResearchJobRecord.id == report_row.job_id,
            ResearchJobRecord.owner_key == owner_key,
            ResearchJobRecord.execution_mode == "simulation",
            ResearchJobRecord.state == "succeeded",
        )
    )
    experiment = (
        db.scalar(
            select(ResearchExperimentRecord).where(
                ResearchExperimentRecord.id == job.experiment_id,
                ResearchExperimentRecord.owner_key == owner_key,
            )
        )
        if job is not None
        else None
    )
    if experiment is None:
        raise PaperStateError("Successful research experiment unavailable")
    _verify_report_provenance(report, experiment)
    configuration = json.loads(experiment.configuration_json)
    backtest_request = configuration.get("backtest_request", {})
    costs = configuration.get("simulation_costs", {})
    if not isinstance(backtest_request, dict) or not isinstance(costs, dict):
        raise PaperStateError("Research input snapshot is invalid")
    starting_balance = Decimal(str(backtest_request.get("starting_balance", "0")))
    currency = str(costs.get("account_currency", ""))
    if not starting_balance.is_finite() or starting_balance <= 0 or len(currency) != 3:
        raise PaperStateError("Research balance or currency is invalid")
    strategy = db.scalar(
        select(StrategyVersionRecord).where(
            StrategyVersionRecord.owner_key == owner_key,
            StrategyVersionRecord.strategy_id == experiment.strategy_id,
            StrategyVersionRecord.semantic_version == experiment.strategy_version,
            StrategyVersionRecord.approved.is_(True),
        )
    )
    policy = db.scalar(
        select(RiskPolicyVersionRecord).where(
            RiskPolicyVersionRecord.owner_key == owner_key,
            RiskPolicyVersionRecord.content_hash == experiment.risk_policy_hash,
            RiskPolicyVersionRecord.approved.is_(True),
        )
    )
    if strategy is None or policy is None:
        raise PaperStateError("Approved research versions are unavailable")
    portfolio_id = str(uuid4())
    try:
        row = PaperPortfolioRecord(
            id=portfolio_id,
            owner_key=owner_key,
            execution_mode="simulation",
            account_hash=None,
            portfolio_key=name,
            currency=currency,
            initial_balance=starting_balance,
            state="paused",
            generation=0,
            dataset_hash=experiment.dataset_hash,
            strategy_version_id=strategy.id,
            risk_policy_version_id=policy.id,
            research_report_id=report_row.id,
            case_key=case_key,
            replay_event_count=len(plan.events),
            last_event_seq=0,
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
        )
        db.add(row)
        _append_audit_event(db, row, "created", request_id=request_id)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise PaperConflict("A portfolio with this name already exists") from None
    return row


def start_paper_portfolio(
    db: Session,
    *,
    owner_key: str,
    portfolio_id: str,
    request_id: str | None = None,
) -> PaperPortfolioRecord | None:
    row = _owned_portfolio(db, owner_key=owner_key, portfolio_id=portfolio_id, lock=True)
    if row is None:
        return None
    if row.state == "fault":
        raise PaperConflict("Faulted paper portfolios cannot be restarted")
    if row.state == "running":
        db.rollback()
        return row
    if row.last_event_seq >= row.replay_event_count:
        row.state = "paused"
        db.rollback()
        return row
    else:
        row.state = "running"
        row.generation += 1
    row.updated_at = datetime.now(UTC)
    _append_audit_event(db, row, "started", request_id=request_id)
    db.commit()
    return row


def pause_paper_portfolio(
    db: Session,
    *,
    owner_key: str,
    portfolio_id: str,
    request_id: str | None = None,
) -> PaperPortfolioRecord | None:
    row = _owned_portfolio(db, owner_key=owner_key, portfolio_id=portfolio_id, lock=True)
    if row is None:
        return None
    if row.state == "running":
        row.state = "paused"
        row.generation += 1
        row.updated_at = datetime.now(UTC)
        _append_audit_event(db, row, "paused", request_id=request_id)
        db.commit()
    else:
        db.rollback()
    return row


def process_paper_batch(
    db: Session,
    *,
    portfolio_id: str,
    owner_key: str | None = None,
    limit: int = REPLAY_BATCH_SIZE,
) -> bool:
    row = db.scalar(
        select(PaperPortfolioRecord)
        .where(
            PaperPortfolioRecord.id == portfolio_id,
            PaperPortfolioRecord.execution_mode == "simulation",
            PaperPortfolioRecord.state == "running",
            *([PaperPortfolioRecord.owner_key == owner_key] if owner_key is not None else []),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        db.rollback()
        return False
    try:
        if row.research_report_id is None:
            raise PaperStateError("Paper portfolio is not bound to a research report")
        report_row, report = _owned_report(
            db,
            owner_key=row.owner_key,
            report_id=row.research_report_id,
        )
        job = db.scalar(
            select(ResearchJobRecord).where(
                ResearchJobRecord.id == report_row.job_id,
                ResearchJobRecord.owner_key == row.owner_key,
                ResearchJobRecord.execution_mode == "simulation",
                ResearchJobRecord.state == "succeeded",
            )
        )
        experiment = (
            db.scalar(
                select(ResearchExperimentRecord).where(
                    ResearchExperimentRecord.id == job.experiment_id,
                    ResearchExperimentRecord.owner_key == row.owner_key,
                )
            )
            if job is not None
            else None
        )
        if experiment is None:
            raise PaperStateError("Successful research experiment unavailable")
        _verify_report_provenance(report, experiment)
        plan = _build_plan(report_row, report, row.case_key)
        if len(plan.events) != row.replay_event_count or row.last_event_seq > len(plan.events):
            raise PaperStateError("Paper replay cursor does not match its immutable report")
        start = row.last_event_seq
        end = min(start + max(1, min(limit, 1000)), len(plan.events))
        for index in range(start, end):
            _append_event(
                db,
                row,
                plan.events[index],
                sequence=index + 1,
                artifact_hash=report_row.artifact_hash,
                margin_rate=plan.margin_rate,
            )
        row.last_event_seq = end
        row.updated_at = datetime.now(UTC)
        if end == len(plan.events):
            _persist_final_position(db, row, plan.final_position)
            row.state = "paused"
            _append_audit_event(db, row, "replay_completed")
        db.commit()
        return True
    except PaperStateError:
        row.state = "fault"
        row.generation += 1
        row.updated_at = datetime.now(UTC)
        _append_audit_event(db, row, "replay_fault")
        db.commit()
        return True
    except Exception:
        db.rollback()
        raise


def recover_running_paper_portfolios(db: Session) -> int:
    """Return interrupted paper replays to paused state before serving requests."""
    rows = db.scalars(
        select(PaperPortfolioRecord)
        .where(
            PaperPortfolioRecord.execution_mode == "simulation",
            PaperPortfolioRecord.state == "running",
        )
        .with_for_update()
    ).all()
    now = datetime.now(UTC)
    for row in rows:
        row.state = "paused"
        row.generation += 1
        row.updated_at = now
        _append_audit_event(db, row, "paused")
    db.commit()
    return len(rows)


def paper_portfolio_events(
    db: Session,
    *,
    owner_key: str,
    portfolio_id: str,
    limit: int,
    before_sequence: int | None = None,
) -> list[PaperLedgerEventRecord] | None:
    portfolio = _owned_portfolio(db, owner_key=owner_key, portfolio_id=portfolio_id)
    if portfolio is None:
        return None
    query = select(PaperLedgerEventRecord).where(
        PaperLedgerEventRecord.portfolio_id == portfolio.id,
        PaperLedgerEventRecord.owner_key == owner_key,
        PaperLedgerEventRecord.execution_mode == "simulation",
    )
    if before_sequence is not None:
        query = query.where(PaperLedgerEventRecord.sequence < before_sequence)
    return list(
        db.scalars(query.order_by(PaperLedgerEventRecord.sequence.desc()).limit(limit)).all()
    )


def _owned_report(
    db: Session, *, owner_key: str, report_id: str
) -> tuple[ResearchReportRecord, BacktestReport]:
    row = db.scalar(
        select(ResearchReportRecord).where(
            ResearchReportRecord.id == report_id,
            ResearchReportRecord.owner_key == owner_key,
            ResearchReportRecord.execution_mode == "simulation",
            ResearchReportRecord.holdout_state == "sealed",
        )
    )
    if row is None or sha256(row.metrics_json.encode()).hexdigest() != row.artifact_hash:
        raise PaperNotFound("Sealed research report unavailable")
    try:
        report = BacktestReport.model_validate_json(row.metrics_json)
    except ValueError:
        raise PaperStateError("Sealed research report is invalid") from None
    if (
        report.holdout_disclosure != "sealed"
        or report.manifest.holdout_inspected
        or any(not split.visible and split.cases for split in report.split_reports)
    ):
        raise PaperStateError("Research report does not satisfy the holdout seal")
    return row, report


def _verify_report_provenance(
    report: BacktestReport,
    experiment: ResearchExperimentRecord,
) -> None:
    manifest = report.manifest
    if (
        manifest.dataset_hash != experiment.dataset_hash
        or manifest.strategy_id != experiment.strategy_id
        or manifest.strategy_version != experiment.strategy_version
        or manifest.strategy_parameter_hash != experiment.strategy_parameter_hash
        or manifest.risk_policy_hash != experiment.risk_policy_hash
        or manifest.base_costs_hash != experiment.costs_hash
        or manifest.implementation_hash != experiment.implementation_hash
        or manifest.dependency_lock_hash != experiment.dependency_lock_hash
        or manifest.code_revision != experiment.code_revision
    ):
        raise PaperStateError("Research report provenance does not match its experiment")


def _build_plan(
    report_row: ResearchReportRecord,
    report: BacktestReport,
    case_key: str,
) -> PaperReplayPlan:
    window_name, separator, scenario_name = case_key.partition(":")
    if not separator:
        raise PaperStateError("Paper replay case is invalid")
    selected: BacktestCase | None = None
    for split in report.split_reports:
        if not split.visible or split.window.name != window_name:
            continue
        for case in split.cases:
            if case.scenario.name == scenario_name:
                selected = case
                break
    if selected is None:
        raise PaperNotFound("Visible research case unavailable")
    result = selected.strategy_result
    plan: list[tuple[int, int, PaperReplayEvent]] = []

    def source_id(kind: str, index: int, at: datetime) -> str:
        return sha256(
            f"{report_row.id}:{case_key}:{kind}:{index}:{at.astimezone(UTC).isoformat()}".encode()
        ).hexdigest()

    for index, fill in enumerate(result.fills):
        intent_id = str(uuid5(NAMESPACE_URL, f"{report_row.id}:{case_key}:intent:{index}"))
        intent_source = source_id("intent", index, fill.time)
        fill_source = source_id("fill", index, fill.time)
        plan.append(
            (
                0,
                index,
                PaperReplayEvent(
                    source_event_id=intent_source,
                    event_type="intent",
                    observed_at=fill.time,
                    instrument=fill.instrument,
                    signed_units=fill.signed_units,
                    intent_id=intent_id,
                    risk_decision=(
                        "approved",
                        ("BACKTEST_SIMULATION_REPLAY",),
                        fill.signed_units,
                    ),
                ),
            )
        )
        plan.append(
            (
                1,
                index,
                PaperReplayEvent(
                    source_event_id=fill_source,
                    event_type="fill",
                    observed_at=fill.time,
                    instrument=fill.instrument,
                    signed_units=fill.signed_units,
                    price=fill.price,
                    intent_id=intent_id,
                ),
            )
        )
        fee = (
            fill.commission
            + fill.slippage_cost
            + fill.gap_stress_cost
            + (fill.spread_cost_estimate or Decimal("0"))
        )
        if fee != 0:
            plan.append(
                (
                    2,
                    index,
                    PaperReplayEvent(
                        source_event_id=source_id("fee", index, fill.time),
                        event_type="fee",
                        observed_at=fill.time,
                        instrument=fill.instrument,
                        fee=fee,
                        intent_id=intent_id,
                    ),
                )
            )
    for index, rejection in enumerate(result.rejected_signals):
        intent_id = str(uuid5(NAMESPACE_URL, f"{report_row.id}:{case_key}:rejection:{index}"))
        plan.append(
            (
                0,
                len(result.fills) + index,
                PaperReplayEvent(
                    source_event_id=source_id("rejected_intent", index, rejection.time),
                    event_type="intent",
                    observed_at=rejection.time,
                    instrument=result.instrument,
                    signed_units=Decimal("0"),
                    intent_id=intent_id,
                    risk_decision=(
                        "rejected",
                        rejection.reason_codes,
                        Decimal("0"),
                    ),
                ),
            )
        )
    for index, financing in enumerate(result.financing_events):
        plan.append(
            (
                3,
                index,
                PaperReplayEvent(
                    source_event_id=source_id("financing", index, financing.time),
                    event_type="financing",
                    observed_at=financing.time,
                    instrument=result.instrument,
                    financing=financing.account_amount,
                ),
            )
        )
    for index, snapshot in enumerate(result.equity_curve):
        plan.append(
            (
                4,
                index,
                PaperReplayEvent(
                    source_event_id=source_id("mark", index, snapshot.time),
                    event_type="mark",
                    observed_at=snapshot.time,
                    instrument=result.instrument,
                    equity_snapshot=snapshot,
                ),
            )
        )
    plan.sort(key=lambda item: (item[2].observed_at, item[0], item[1], item[2].source_event_id))
    return PaperReplayPlan(
        events=tuple(event for _priority, _index, event in plan),
        final_position=result.open_position,
        instrument=result.instrument,
        margin_rate=report.manifest.instrument_spec.margin_rate,
    )


def _append_event(
    db: Session,
    portfolio: PaperPortfolioRecord,
    item: PaperReplayEvent,
    *,
    sequence: int,
    artifact_hash: str,
    margin_rate: Decimal,
) -> None:
    payload = {
        "mode": "simulation",
        "source": REPLAY_SOURCE,
        "sourceEventId": item.source_event_id,
        "eventType": item.event_type,
        "observedAt": item.observed_at.astimezone(UTC).isoformat(),
        "instrument": item.instrument,
        "signedUnits": None if item.signed_units is None else str(item.signed_units),
        "price": None if item.price is None else str(item.price),
        "fee": None if item.fee is None else str(item.fee),
        "financing": None if item.financing is None else str(item.financing),
    }
    db.add(
        PaperLedgerEventRecord(
            id=str(uuid5(NAMESPACE_URL, f"{portfolio.id}:{item.source_event_id}")),
            portfolio_id=portfolio.id,
            owner_key=portfolio.owner_key,
            execution_mode="simulation",
            sequence=sequence,
            source_event_id=item.source_event_id,
            event_type=item.event_type,
            instrument=item.instrument,
            signed_units=item.signed_units,
            price=item.price,
            conversion_rate=None,
            fee=item.fee,
            financing=item.financing,
            external_flow=None,
            currency=portfolio.currency,
            observed_at=item.observed_at,
            intent_id=item.intent_id,
            payload_hash=sha256(
                json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest(),
        )
    )
    if item.risk_decision is not None and item.intent_id is not None:
        decision, reason_codes, units = item.risk_decision
        db.add(
            PaperRiskDecisionRecord(
                id=str(uuid5(NAMESPACE_URL, f"{portfolio.id}:{item.intent_id}:risk")),
                portfolio_id=portfolio.id,
                owner_key=portfolio.owner_key,
                execution_mode="simulation",
                generation=portfolio.generation,
                event_seq=sequence,
                risk_policy_version_id=portfolio.risk_policy_version_id,
                snapshot_hash=sha256(f"{item.source_event_id}:snapshot".encode()).hexdigest(),
                input_hash=artifact_hash,
                decision=decision,
                reason_codes_json=json.dumps(list(reason_codes), separators=(",", ":")),
                signed_units=units,
                observed_at=item.observed_at,
            )
        )
    if item.equity_snapshot is not None:
        snapshot = item.equity_snapshot
        db.add(
            PaperEquitySnapshotRecord(
                id=str(uuid5(NAMESPACE_URL, f"{portfolio.id}:{item.source_event_id}:equity")),
                portfolio_id=portfolio.id,
                owner_key=portfolio.owner_key,
                execution_mode="simulation",
                event_seq=sequence,
                currency=portfolio.currency,
                balance=snapshot.cash_balance,
                nav=snapshot.nav,
                unrealized=snapshot.unrealized_pnl,
                margin_used=snapshot.gross_notional * margin_rate,
                high_water_nav=snapshot.high_water_nav,
                source_mark_id=item.source_event_id,
                captured_at=snapshot.time,
            )
        )


def _persist_final_position(
    db: Session,
    portfolio: PaperPortfolioRecord,
    position: SimulatedPosition | None,
) -> None:
    if position is None:
        return
    if position.signed_units == 0:
        return
    db.add(
        PaperPositionLotRecord(
            id=str(uuid5(NAMESPACE_URL, f"{portfolio.id}:{portfolio.research_report_id}:open-lot")),
            portfolio_id=portfolio.id,
            owner_key=portfolio.owner_key,
            execution_mode="simulation",
            lot_id=str(uuid5(NAMESPACE_URL, f"{portfolio.id}:{portfolio.research_report_id}:lot")),
            instrument=position.instrument,
            remaining_units=position.signed_units,
            entry_price=position.entry_price,
            opened_at=position.entry_time,
            last_event_seq=portfolio.replay_event_count,
        )
    )


def _owned_portfolio(
    db: Session,
    *,
    owner_key: str,
    portfolio_id: str,
    lock: bool = False,
) -> PaperPortfolioRecord | None:
    query = select(PaperPortfolioRecord).where(
        PaperPortfolioRecord.id == portfolio_id,
        PaperPortfolioRecord.owner_key == owner_key,
        PaperPortfolioRecord.execution_mode == "simulation",
    )
    if lock:
        query = query.with_for_update()
    return db.scalar(query.execution_options(populate_existing=True))


def _append_audit_event(
    db: Session,
    portfolio: PaperPortfolioRecord,
    event_type: str,
    *,
    request_id: str | None = None,
) -> None:
    db.add(
        PaperAuditEventRecord(
            id=str(uuid4()),
            portfolio_id=portfolio.id,
            owner_key=portfolio.owner_key,
            execution_mode="simulation",
            generation=portfolio.generation,
            event_type=event_type,
            request_id=request_id or str(uuid4()),
            created_at=datetime.now(UTC),
        )
    )
