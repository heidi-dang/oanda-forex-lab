"""Fail-closed OANDA Practice order, control, and reconciliation workflow."""

from __future__ import annotations

import hashlib
import json
import os
import struct
import threading
import uuid
from contextlib import AbstractContextManager
from datetime import UTC, datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Any

from pydantic import SecretStr
from sqlalchemy import func, select, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.brokers.oanda_practice_orders import (
    MarketOrderInstruction,
    PracticeOrderClient,
    PracticeOrderError,
    PracticeOrderRejected,
    PracticeOrderResponse,
)
from backend.brokers.oanda_read_only import (
    PracticeAccountState,
    PracticeReadOnlyClient,
)
from backend.brokers.oanda_schemas import BrokerTransaction, PracticeTransactionsPage
from backend.core.config import Settings
from backend.core.identity import practice_account_hash, practice_control_id
from backend.domain.instruments import InstrumentSpec
from backend.domain.signals import Signal
from backend.execution.state import IntentState, transition_state
from backend.risk.context import (
    RiskSnapshotSource,
    build_authoritative_practice_context,
    risk_context_binding_hash,
)
from backend.risk.engine import RiskContext, RiskDecision, RiskEngine
from backend.storage.models import (
    AuditEvent,
    PracticeBrokerTransaction,
    PracticeOrderIntent,
    PracticeReconciliationRecord,
    PracticeRiskReductionIntent,
    PracticeRiskSnapshotRecord,
    PracticeRuntimeControl,
    PracticeTradeProjection,
)

ACTIVE_RESERVATION_STATES = (
    "reserved",
    "submitting",
    "unknown",
    "acknowledged",
    "working",
    "part_filled",
)
CREATE_ORDER_TRANSACTION_TYPES = frozenset({"ORDER_CREATE", "MARKET_ORDER"})
RECONCILABLE_TRANSACTION_TYPES = frozenset(
    {
        "ORDER_CREATE",
        "MARKET_ORDER",
        "LIMIT_ORDER",
        "STOP_LOSS_ORDER",
        "ORDER_FILL",
        "ORDER_CANCEL",
        "ORDER_CANCEL_REJECT",
        "ORDER_REJECT",
        "ORDER_REISSUE",
        "ORDER_REISSUE_REJECT",
    }
)
UTC_DAY_ATTEMPT_STATES = (*ACTIVE_RESERVATION_STATES, "filled", "cancelled", "rejected", "expired")
RECONCILIATION_MAX_AGE = timedelta(seconds=15)
STABLE_SNAPSHOT_ATTEMPTS = 3
_PROCESS_LOCKS: dict[str, threading.Lock] = {}
_PROCESS_LOCKS_GUARD = threading.Lock()


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _risk_evaluation_json(
    context: RiskContext,
    reservations: tuple[PracticeOrderIntent, ...] = (),
) -> str:
    return _canonical_json(
        {
            "risk_snapshot_id": context.risk_snapshot_id,
            "risk_snapshot_hash": context.risk_snapshot_hash,
            "evaluated_context": context.model_dump(
                mode="json",
                exclude={"risk_snapshot_payload"},
            ),
            "reserved_intents": [
                {
                    "id": intent.id,
                    "state": intent.state,
                    "instrument": intent.instrument,
                    "estimated_loss": format(intent.estimated_loss, "f"),
                    "estimated_notional": format(intent.estimated_notional, "f"),
                    "estimated_margin": format(intent.estimated_margin, "f"),
                }
                for intent in sorted(reservations, key=lambda row: row.id)
            ],
        }
    )


def _risk_decision_hash(decision: RiskDecision, evaluation_json: str) -> str:
    return hashlib.sha256(
        _canonical_json(
            {
                "decision": decision.model_dump(mode="json"),
                "evaluation": json.loads(evaluation_json),
            }
        ).encode()
    ).hexdigest()


def _blocked_decision_hash(
    context: RiskContext,
    reason: str,
    evaluation_json: str,
) -> str:
    return hashlib.sha256(
        _canonical_json(
            {
                "approved": False,
                "reason": _safe_error_code(reason),
                "risk_snapshot_hash": context.risk_snapshot_hash,
                "evaluation": json.loads(evaluation_json),
            }
        ).encode()
    ).hexdigest()


def _intent_dedupe_key(account_hash: str, signal: Signal) -> str:
    key = {
        "execution_mode": "practice",
        "account_hash": account_hash,
        "instrument": signal.instrument,
        "strategy_id": signal.strategy_id,
        "strategy_version": signal.strategy_version,
        "parameter_hash": signal.parameter_hash,
        "bar_end_utc": signal.bar_end_utc.isoformat(),
        "side": signal.side,
    }
    return hashlib.sha256(_canonical_json(key).encode()).hexdigest()


def _stop_price(context: RiskContext, spec: InstrumentSpec, signed_units: Decimal) -> Decimal:
    distance = context.signal.stop_distance
    if distance is None or distance <= 0:
        raise ValueError("An approved Practice order must have a positive stop distance")
    quantum = Decimal("1").scaleb(-spec.display_precision)
    raw_stop = context.price - distance if signed_units > 0 else context.price + distance
    stop = raw_stop.quantize(quantum, rounding=ROUND_FLOOR if signed_units > 0 else ROUND_CEILING)
    if stop <= 0:
        raise ValueError("The protective stop is not a positive price")
    return stop


def _stop_distance_from_price(
    context: RiskContext, stop_price: Decimal, signed_units: Decimal
) -> Decimal:
    if signed_units > 0:
        return context.price - stop_price
    return stop_price - context.price


def _adverse_price_bound(
    context: RiskContext,
    spec: InstrumentSpec,
    signed_units: Decimal,
) -> Decimal:
    delta = context.max_adverse_price_delta
    if delta is None or delta <= 0:
        raise ValueError("Practice submission requires a positive adverse-price bound")
    raw_bound = context.price + delta if signed_units > 0 else context.price - delta
    quantum = Decimal("1").scaleb(-spec.display_precision)
    bound = raw_bound.quantize(
        quantum,
        rounding=ROUND_CEILING if signed_units > 0 else ROUND_FLOOR,
    )
    if bound <= 0:
        raise ValueError("The adverse-price bound must be positive")
    return bound


def _maximum_exposure_price(context: RiskContext, spec: InstrumentSpec) -> Decimal:
    delta = context.max_adverse_price_delta
    if delta is None or delta <= 0:
        raise ValueError("Practice exposure sizing requires a positive adverse-price bound")
    quantum = Decimal("1").scaleb(-spec.display_precision)
    maximum = (context.price + delta).quantize(quantum, rounding=ROUND_CEILING)
    if maximum <= 0:
        raise ValueError("The conservative exposure price must be positive")
    return maximum


def _json_transaction(transaction: BrokerTransaction) -> str:
    # accountID is used only for an in-memory equality check and is never persisted.
    return _canonical_json(transaction.model_dump(mode="json", exclude={"account_id"}))


def _set_intent_state(intent: PracticeOrderIntent, target: IntentState) -> None:
    intent.state = transition_state(intent.state, target).value


class _ExecutorLock(AbstractContextManager["_ExecutorLock"]):
    """A scoped PostgreSQL session lock (SQLite only in unit tests)."""

    def __init__(
        self,
        session: Session,
        *,
        allow_sqlite_for_tests: bool,
        blocking: bool = False,
        scope_key: str = "practice",
    ) -> None:
        self._session = session
        self._allow_sqlite_for_tests = allow_sqlite_for_tests
        self._blocking = blocking
        lock_bytes = hashlib.sha256(scope_key.encode("utf-8")).digest()[:8]
        self._lock_key = struct.unpack(">ii", lock_bytes)
        self._connection: Any = None
        self._local_lock: threading.Lock | None = None
        self.acquired = False

    def __enter__(self) -> _ExecutorLock:
        bind = self._session.get_bind()
        engine: Engine = bind.engine if isinstance(bind, Connection) else bind
        dialect = engine.dialect.name
        if dialect == "postgresql":
            self._connection = engine.connect()
            self._connection.execute(
                text("SELECT set_config('application_name', :app_name, false)"),
                {"app_name": f"oanda-practice-executor-{os.getpid()}"},
            )
            if self._blocking:
                self._connection.execute(
                    text("SELECT pg_advisory_lock(:key_one, :key_two)"),
                    {"key_one": self._lock_key[0], "key_two": self._lock_key[1]},
                )
                self.acquired = True
            else:
                acquired = self._connection.execute(
                    text("SELECT pg_try_advisory_lock(:key_one, :key_two)"),
                    {"key_one": self._lock_key[0], "key_two": self._lock_key[1]},
                ).scalar_one()
                self.acquired = bool(acquired)
            return self
        if dialect == "sqlite" and self._allow_sqlite_for_tests:
            lock_name = str(engine.url)
            with _PROCESS_LOCKS_GUARD:
                self._local_lock = _PROCESS_LOCKS.setdefault(lock_name, threading.Lock())
            self.acquired = self._local_lock.acquire(blocking=self._blocking)
            return self
        raise PracticeOrderError("Practice executor requires PostgreSQL")

    def assert_held(self) -> None:
        if not self.acquired:
            raise PracticeOrderError("Practice execution coordinator is unavailable")
        if self._connection is None:
            if self._local_lock is None or not self._local_lock.locked():
                raise PracticeOrderError("Practice execution coordinator is unavailable")
            return
        try:
            held = self._connection.execute(
                text(
                    "SELECT EXISTS ("
                    "SELECT 1 FROM pg_locks "
                    "WHERE locktype = 'advisory' AND granted "
                    "AND pid = pg_backend_pid() AND objsubid = 2 "
                    "AND classid::bigint = (CAST(:key_one AS BIGINT) & 4294967295) "
                    "AND objid::bigint = (CAST(:key_two AS BIGINT) & 4294967295)"
                    ")"
                ),
                {"key_one": self._lock_key[0], "key_two": self._lock_key[1]},
            ).scalar_one()
        except Exception:
            raise PracticeOrderError("Practice execution coordinator was lost") from None
        if not held:
            raise PracticeOrderError("Practice execution coordinator was lost")

    def __exit__(self, *_: object) -> None:
        if self._connection is not None:
            try:
                if (
                    self.acquired
                    and not self._connection.closed
                    and not self._connection.invalidated
                ):
                    self._connection.execute(
                        text("SELECT pg_advisory_unlock(:key_one, :key_two)"),
                        {"key_one": self._lock_key[0], "key_two": self._lock_key[1]},
                    )
                    self._connection.commit()
            except Exception:
                # A lost connection releases its session-level lock at PostgreSQL.
                # Durable submitting intents remain unresolved and block new risk.
                pass
            finally:
                self._connection.close()
        if self.acquired and self._local_lock is not None:
            self._local_lock.release()
        self.acquired = False


class PracticeExecutionService:
    """Owns Practice order transitions; it never submits live or simulation orders."""

    def __init__(
        self,
        settings: Settings,
        *,
        order_client: PracticeOrderClient | None = None,
        read_client: PracticeReadOnlyClient | None = None,
        risk_engine: RiskEngine | None = None,
        clock: Any = _utc_now,
        allow_sqlite_for_tests: bool = False,
        allow_test_submission: bool = False,
    ) -> None:
        self.settings = settings
        self.order_client = order_client
        self.read_client = read_client
        self.risk_engine = risk_engine or RiskEngine()
        self.clock = clock
        self.allow_sqlite_for_tests = allow_sqlite_for_tests
        self.allow_test_submission = allow_test_submission

    def _executor_lock(self, session: Session, *, blocking: bool = False) -> _ExecutorLock:
        # One lock serializes account switches and control changes across identities.
        return _ExecutorLock(
            session,
            allow_sqlite_for_tests=self.allow_sqlite_for_tests,
            blocking=blocking,
            scope_key="practice-singleton",
        )

    def _persist_risk_snapshot(
        self,
        session: Session,
        *,
        account_hash: str,
        context: RiskContext,
    ) -> PracticeRiskSnapshotRecord:
        snapshot_id = context.risk_snapshot_id
        snapshot_hash = context.risk_snapshot_hash
        payload = context.risk_snapshot_payload
        if (
            snapshot_id is None
            or snapshot_hash is None
            or payload is None
            or context.risk_scope_hash is None
            or context.risk_account_hash != account_hash
            or context.risk_snapshot_at is None
            or context.reconciliation_at is None
            or context.risk_control_state is None
            or context.control_generation is None
            or context.risk_context_binding_hash != risk_context_binding_hash(context)
            or hashlib.sha256(payload.encode("utf-8")).hexdigest() != snapshot_hash
        ):
            raise PracticeOrderError("Authoritative risk snapshot evidence is incomplete")
        existing = session.get(PracticeRiskSnapshotRecord, snapshot_id)
        if existing is not None:
            if (
                existing.snapshot_hash != snapshot_hash
                or existing.execution_mode != "practice"
                or existing.account_hash != account_hash
                or existing.scope_hash != context.risk_scope_hash
            ):
                raise PracticeOrderError("Risk snapshot identifier conflicts with stored evidence")
            return existing
        record = PracticeRiskSnapshotRecord(
            id=snapshot_id,
            execution_mode="practice",
            scope_hash=context.risk_scope_hash,
            account_hash=account_hash,
            snapshot_hash=snapshot_hash,
            control_generation=context.control_generation,
            control_state=context.risk_control_state,
            captured_at=context.risk_snapshot_at,
            reconciled_at=context.reconciliation_at,
            instrument=context.signal.instrument,
            strategy_id=context.signal.strategy_id,
            strategy_version=context.signal.strategy_version,
            parameter_hash=context.signal.parameter_hash,
            risk_policy_hash=self.risk_engine.policy.policy_hash,
            strategy_frozen=context.strategy_frozen,
            risk_policy_approved=context.risk_policy_approved,
            nav=context.nav,
            day_start_nav=context.day_start_nav,
            high_water_nav_adjusted=context.high_water_nav_adjusted,
            cumulative_external_flows=context.cumulative_external_flows,
            daily_external_flows=context.daily_external_flows,
            open_and_reserved_stop_risk=context.open_and_reserved_stop_risk,
            gross_notional=context.gross_notional,
            current_margin=context.current_margin,
            current_position_units=context.current_position_units,
            current_position_instrument=context.current_position_instrument,
            open_positions=context.open_positions,
            order_attempts_today=context.order_attempts_today,
            consecutive_losses=context.consecutive_losses,
            quote_time=context.quote_time,
            price=context.price,
            spread=context.spread,
            quote_to_account_rate=context.quote_to_account_rate,
            source_context_json=payload,
            created_at=self.clock(),
        )
        session.add(record)
        try:
            session.flush()
            return record
        except IntegrityError:
            session.rollback()
            existing = session.get(PracticeRiskSnapshotRecord, snapshot_id)
            if (
                existing is not None
                and existing.execution_mode == "practice"
                and existing.snapshot_hash == snapshot_hash
                and existing.account_hash == account_hash
                and existing.scope_hash == context.risk_scope_hash
            ):
                return existing
            raise

    def _audit(self, session: Session, event_type: str, context: dict[str, object]) -> None:
        account_hash = practice_account_hash(self.settings)
        session.add(
            AuditEvent(
                id=str(uuid.uuid4()),
                actor=(
                    "owner"
                    if event_type
                    in {
                        "practice.armed",
                        "practice.paused",
                        "practice.emergency_stop",
                        "practice.fault_reset",
                    }
                    else "engine"
                ),
                event_type=event_type,
                request_id=str(uuid.uuid4()),
                context_json=_canonical_json(context),
                account_hash=account_hash,
                created_at=self.clock(),
            )
        )

    @property
    def account_scope_hash(self) -> str:
        return self._account_hash()

    def ensure_control(self, session: Session) -> PracticeRuntimeControl:
        account_hash = self._account_hash()
        control_id = practice_control_id(account_hash)
        control = session.get(PracticeRuntimeControl, control_id)
        if control is not None:
            return control
        now = self.clock()
        control = PracticeRuntimeControl(
            id=control_id,
            execution_mode="practice",
            account_hash=account_hash,
            state="paused",
            generation=0,
            reconciliation_healthy=False,
            updated_at=now,
        )
        session.add(control)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            existing = session.get(PracticeRuntimeControl, control_id)
            if existing is None:
                raise
            return existing
        return control

    def _lock_control(self, session: Session) -> PracticeRuntimeControl:
        """Serialize durable owner-control transitions on the database row."""
        account_hash = self._account_hash()
        self.ensure_control(session)
        other_controls = list(
            session.scalars(
                select(PracticeRuntimeControl)
                .where(
                    PracticeRuntimeControl.account_hash.is_(None)
                    | (PracticeRuntimeControl.account_hash != account_hash)
                )
                .with_for_update()
            )
        )
        for other in other_controls:
            if other.state != "fault":
                other.state = "paused"
                other.latch_reason = "account_scope_changed"
            elif other.latch_reason is None:
                other.latch_reason = "account_scope_changed"
            other.generation += 1
            other.reconciliation_healthy = False
            other.updated_at = self.clock()
            self._audit(
                session,
                "practice.account_scope_paused",
                {
                    "previous_account_hash": other.account_hash,
                    "active_account_hash": account_hash,
                    "generation": other.generation,
                },
            )
        control = session.scalar(
            select(PracticeRuntimeControl)
            .where(PracticeRuntimeControl.id == practice_control_id(account_hash))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if control is None:
            raise PracticeOrderError("Practice runtime control is unavailable")
        return control

    def read_control(self, session: Session) -> PracticeRuntimeControl | None:
        account_hash = practice_account_hash(self.settings)
        if account_hash is None:
            return None
        return session.get(PracticeRuntimeControl, practice_control_id(account_hash))

    def startup_pause(self, session: Session) -> int:
        """Every process start invalidates any previous arm and recovers before dispatch."""
        with self._executor_lock(session, blocking=True) as lock:
            lock.assert_held()
            control = self._lock_control(session)
            # A process restart must never clear an emergency/unknown-order fault.
            if control.state != "fault":
                control.state = "paused"
                control.latch_reason = "process_restart"
            control.generation += 1
            control.reconciliation_healthy = False
            control.updated_at = self.clock()
            self._audit(session, "practice.startup_paused", {"generation": control.generation})
            session.commit()
            return self.recover_incomplete_intents(session)

    def pause(self, session: Session) -> PracticeRuntimeControl:
        with self._executor_lock(session, blocking=True) as lock:
            lock.assert_held()
            control = self._lock_control(session)
            if control.state != "fault":
                control.state = "paused"
                control.latch_reason = "owner_paused"
            control.generation += 1
            control.reconciliation_healthy = False
            control.updated_at = self.clock()
            self._audit(session, "practice.paused", {"generation": control.generation})
            session.commit()
            return control

    def emergency_stop(self, session: Session) -> PracticeRuntimeControl:
        with self._executor_lock(session, blocking=True) as lock:
            lock.assert_held()
            control = self._lock_control(session)
            control.state = "fault"
            control.generation += 1
            control.latch_reason = "owner_emergency_stop"
            control.reconciliation_healthy = False
            control.updated_at = self.clock()
            self._audit(session, "practice.emergency_stop", {"generation": control.generation})
            session.commit()
            return control

    def arm(self, session: Session, *, confirmation: str) -> PracticeRuntimeControl:
        with self._executor_lock(session, blocking=True) as lock:
            lock.assert_held()
            self._require_submission_configuration(session)
            if confirmation != "ARM PRACTICE":
                raise PracticeOrderError("Explicit Practice arm confirmation is required")
            control = self._lock_control(session)
            if control.state == "fault":
                raise PracticeOrderError("Fault latch requires explicit authenticated reset")
            now = self.clock()
            if (
                control.last_reconciled_at is None
                or _as_utc(control.last_reconciled_at) > now
                or now - _as_utc(control.last_reconciled_at) > RECONCILIATION_MAX_AGE
                or not control.reconciliation_healthy
            ):
                raise PracticeOrderError("A fresh clean Practice reconciliation is required")
            unresolved = session.scalar(
                select(func.count())
                .select_from(PracticeOrderIntent)
                .where(
                    PracticeOrderIntent.execution_mode == "practice",
                    PracticeOrderIntent.account_hash == self._account_hash(),
                    PracticeOrderIntent.state.in_(("unknown", "submitting", "part_filled")),
                )
            )
            unresolved_reductions = session.scalar(
                select(func.count())
                .select_from(PracticeRiskReductionIntent)
                .where(
                    PracticeRiskReductionIntent.execution_mode == "practice",
                    PracticeRiskReductionIntent.account_hash == self._account_hash(),
                    PracticeRiskReductionIntent.state.in_(("submitting", "unknown", "partial")),
                )
            )
            if unresolved or unresolved_reductions:
                raise PracticeOrderError("Unresolved Practice orders prevent arming")
            if control.state == "armed":
                return control
            control.state = "armed"
            control.generation += 1
            control.latch_reason = None
            control.updated_at = now
            self._audit(session, "practice.armed", {"generation": control.generation})
            session.commit()
            return control

    def reset_fault(self, session: Session, *, confirmation: str) -> PracticeRuntimeControl:
        """Explicitly clear a fault only after independent clean reconciliation."""
        with self._executor_lock(session, blocking=True) as lock:
            lock.assert_held()
            if confirmation != "RESET PRACTICE FAULT":
                raise PracticeOrderError("Explicit fault reset confirmation is required")
            control = self._lock_control(session)
            if control.state != "fault":
                raise PracticeOrderError("Only a faulted Practice engine may be reset")
            now = self.clock()
            if (
                control.last_reconciled_at is None
                or _as_utc(control.last_reconciled_at) > now
                or now - _as_utc(control.last_reconciled_at) > RECONCILIATION_MAX_AGE
                or not control.reconciliation_healthy
            ):
                raise PracticeOrderError("A fresh clean Practice reconciliation is required")
            unresolved = session.scalar(
                select(func.count())
                .select_from(PracticeOrderIntent)
                .where(
                    PracticeOrderIntent.execution_mode == "practice",
                    PracticeOrderIntent.account_hash == self._account_hash(),
                    PracticeOrderIntent.state.in_(
                        ("unknown", "submitting", "part_filled", "working")
                    ),
                )
            )
            unresolved_reductions = session.scalar(
                select(func.count())
                .select_from(PracticeRiskReductionIntent)
                .where(
                    PracticeRiskReductionIntent.execution_mode == "practice",
                    PracticeRiskReductionIntent.account_hash == self._account_hash(),
                    PracticeRiskReductionIntent.state.in_(("submitting", "unknown", "partial")),
                )
            )
            if unresolved or unresolved_reductions:
                raise PracticeOrderError("Unresolved Practice orders prevent fault reset")
            control.state = "paused"
            control.generation += 1
            control.latch_reason = "owner_fault_reset"
            control.updated_at = now
            self._audit(session, "practice.fault_reset", {"generation": control.generation})
            session.commit()
            return control

    def submit(
        self,
        session: Session,
        *,
        signal: Signal,
        risk_snapshot: RiskSnapshotSource,
        instrument: InstrumentSpec,
    ) -> PracticeOrderIntent:
        """Serialize each risk check, reservation, and single broker submission."""
        control = self.ensure_control(session)
        account_hash = self._account_hash()
        dedupe_key = _intent_dedupe_key(account_hash, signal)
        existing = session.scalar(
            select(PracticeOrderIntent).where(
                PracticeOrderIntent.execution_mode == "practice",
                PracticeOrderIntent.account_hash == account_hash,
                PracticeOrderIntent.dedupe_key == dedupe_key,
            )
        )
        if existing is not None:
            return existing

        now = self.clock()
        context = build_authoritative_practice_context(
            risk_snapshot,
            signal=signal,
            expected_scope_hash=account_hash,
            expected_account_hash=account_hash,
            policy=self.risk_engine.policy,
            now=now,
        )
        if context.risk_snapshot_hash is not None and context.risk_account_hash == account_hash:
            self._persist_risk_snapshot(session, account_hash=account_hash, context=context)
        if signal.side == "FLAT":
            return self._persist_blocked(
                session,
                signal=signal,
                context=context,
                instrument=instrument,
                dedupe_key=dedupe_key,
                account_hash=account_hash,
                reason="RISK_REDUCING_EXIT_REQUIRES_SEPARATE_CLOSE_PATH",
            )
        if (
            context.risk_snapshot_hash is None
            or context.risk_snapshot_id is None
            or context.risk_snapshot_payload is None
        ):
            return self._persist_blocked(
                session,
                signal=signal,
                context=context,
                instrument=instrument,
                dedupe_key=dedupe_key,
                account_hash=account_hash,
                reason="AUTHORITATIVE_RISK_SNAPSHOT_REQUIRED",
            )
        if context.risk_account_hash != account_hash:
            return self._persist_blocked(
                session,
                signal=signal,
                context=context,
                instrument=instrument,
                dedupe_key=dedupe_key,
                account_hash=account_hash,
                reason="RISK_SNAPSHOT_ACCOUNT_MISMATCH",
            )
        if not context.g1_passed or not context.g2_passed:
            missing_gates = []
            if not context.g1_passed:
                missing_gates.append("G1_NOT_PASSED")
            if not context.g2_passed:
                missing_gates.append("G2_NOT_PASSED")
            return self._persist_blocked(
                session,
                signal=signal,
                context=context,
                instrument=instrument,
                dedupe_key=dedupe_key,
                account_hash=account_hash,
                reason=",".join(missing_gates),
            )
        self._require_submission_configuration(session)
        if context.signal != signal or instrument.name != signal.instrument:
            raise PracticeOrderError("Practice order inputs do not match the approved signal")
        if (
            control.state != "armed"
            or not control.reconciliation_healthy
            or control.last_reconciled_at is None
            or _as_utc(control.last_reconciled_at) > now
            or now - _as_utc(control.last_reconciled_at) > RECONCILIATION_MAX_AGE
        ):
            return self._persist_blocked(
                session,
                signal=signal,
                context=context,
                instrument=instrument,
                dedupe_key=dedupe_key,
                account_hash=account_hash,
                reason="PRACTICE_NOT_READY",
            )
        if self.order_client is None:
            return self._persist_blocked(
                session,
                signal=signal,
                context=context,
                instrument=instrument,
                dedupe_key=dedupe_key,
                account_hash=account_hash,
                reason="PRACTICE_ORDER_CLIENT_UNAVAILABLE",
            )

        with self._executor_lock(session) as lock:
            if not lock.acquired:
                return self._persist_blocked(
                    session,
                    signal=signal,
                    context=context,
                    instrument=instrument,
                    dedupe_key=dedupe_key,
                    account_hash=account_hash,
                    reason="EXECUTOR_LOCK_UNAVAILABLE",
                )
            lock.assert_held()
            raced = session.scalar(
                select(PracticeOrderIntent).where(
                    PracticeOrderIntent.execution_mode == "practice",
                    PracticeOrderIntent.account_hash == account_hash,
                    PracticeOrderIntent.dedupe_key == dedupe_key,
                )
            )
            if raced is not None:
                return raced
            current_control = session.get(
                PracticeRuntimeControl,
                practice_control_id(account_hash),
                populate_existing=True,
            )
            if (
                current_control is None
                or current_control.state != "armed"
                or not current_control.reconciliation_healthy
                or current_control.last_reconciled_at is None
                or _as_utc(current_control.last_reconciled_at) > self.clock()
                or self.clock() - _as_utc(current_control.last_reconciled_at)
                > RECONCILIATION_MAX_AGE
            ):
                return self._persist_blocked(
                    session,
                    signal=signal,
                    context=context,
                    instrument=instrument,
                    dedupe_key=dedupe_key,
                    account_hash=account_hash,
                    reason="PRACTICE_NOT_READY",
                )
            if context.control_generation != current_control.generation:
                return self._persist_blocked(
                    session,
                    signal=signal,
                    context=context,
                    instrument=instrument,
                    dedupe_key=dedupe_key,
                    account_hash=account_hash,
                    reason="RISK_SNAPSHOT_CONTROL_GENERATION_MISMATCH",
                )
            return self._reserve_and_send(
                session,
                signal=signal,
                context=context,
                instrument=instrument,
                dedupe_key=dedupe_key,
                account_hash=account_hash,
                control_generation=current_control.generation,
                coordinator=lock,
            )

    def _reserve_and_send(
        self,
        session: Session,
        *,
        signal: Signal,
        context: RiskContext,
        instrument: InstrumentSpec,
        dedupe_key: str,
        account_hash: str,
        control_generation: int,
        coordinator: _ExecutorLock,
    ) -> PracticeOrderIntent:
        """Called with the single-executor lock held through reservation and POST."""
        if self.order_client is None:
            raise PracticeOrderError("Practice order client is unavailable")
        now = self.clock()
        reservation = self._active_reservations(session, account_hash)
        daily_attempts = self._daily_attempts(session, account_hash, now)
        unresolved = any(row.state in {"unknown", "submitting"} for row in reservation)
        reserved_risk = sum((row.estimated_loss for row in reservation), Decimal("0"))
        reserved_notional = sum((row.estimated_notional for row in reservation), Decimal("0"))
        reserved_margin = sum((row.estimated_margin for row in reservation), Decimal("0"))
        practice_context = context.model_copy(
            update={
                "execution_mode": "practice",
                "local_research_run": False,
                "practice_submission_authorized": True,
                "paused": False,
                "database_available": True,
                "duplicate": False,
                "unresolved_order": context.unresolved_order or unresolved,
                "order_attempts_today": max(context.order_attempts_today, daily_attempts),
                "open_and_reserved_stop_risk": (
                    context.open_and_reserved_stop_risk + reserved_risk
                ),
                "gross_notional": context.gross_notional + reserved_notional,
                "current_margin": context.current_margin + reserved_margin,
                "open_positions": context.open_positions + len(reservation),
            }
        )
        decision = self.risk_engine.evaluate(practice_context)
        if not decision.approved:
            return self._persist_blocked(
                session,
                signal=signal,
                context=practice_context,
                instrument=instrument,
                dedupe_key=dedupe_key,
                account_hash=account_hash,
                reason=",".join(reason.value for reason in decision.reason_codes),
                reserved_intents=tuple(reservation),
            )

        stop = _stop_price(practice_context, instrument, decision.signed_units)
        try:
            price_bound = _adverse_price_bound(
                practice_context,
                instrument,
                decision.signed_units,
            )
        except ValueError:
            return self._persist_blocked(
                session,
                signal=signal,
                context=practice_context,
                instrument=instrument,
                dedupe_key=dedupe_key,
                account_hash=account_hash,
                reason="INVALID_PRICE_BOUND",
                reserved_intents=tuple(reservation),
            )
        worst_case_stop_distance = _stop_distance_from_price(
            practice_context.model_copy(update={"price": price_bound}),
            stop,
            decision.signed_units,
        )
        if worst_case_stop_distance <= 0:
            return self._persist_blocked(
                session,
                signal=signal,
                context=practice_context,
                instrument=instrument,
                dedupe_key=dedupe_key,
                account_hash=account_hash,
                reason="INVALID_ROUNDED_STOP",
                reserved_intents=tuple(reservation),
            )
        original_price = practice_context.price
        adjusted_signal = signal.model_copy(update={"stop_distance": worst_case_stop_distance})
        try:
            maximum_exposure_price = _maximum_exposure_price(practice_context, instrument)
        except ValueError:
            return self._persist_blocked(
                session,
                signal=signal,
                context=practice_context,
                instrument=instrument,
                dedupe_key=dedupe_key,
                account_hash=account_hash,
                reason="INVALID_EXPOSURE_PRICE",
                reserved_intents=tuple(reservation),
            )
        price_ratio = maximum_exposure_price / original_price
        practice_context = practice_context.model_copy(
            update={
                "signal": adjusted_signal,
                "price": price_bound,
                "notional_per_unit_account": (
                    practice_context.notional_per_unit_account * price_ratio
                    if practice_context.notional_per_unit_account is not None
                    else None
                ),
                "margin_per_unit_account": (
                    practice_context.margin_per_unit_account * price_ratio
                    if practice_context.margin_per_unit_account is not None
                    else None
                ),
            }
        )
        decision = self.risk_engine.evaluate(practice_context)
        if not decision.approved:
            return self._persist_blocked(
                session,
                signal=signal,
                context=practice_context,
                instrument=instrument,
                dedupe_key=dedupe_key,
                account_hash=account_hash,
                reason=",".join(reason.value for reason in decision.reason_codes),
                reserved_intents=tuple(reservation),
            )
        stop = _stop_price(practice_context, instrument, decision.signed_units)
        client_id = hashlib.sha256(dedupe_key.encode()).hexdigest()[:32]
        evaluation_json = _risk_evaluation_json(practice_context, tuple(reservation))
        risk_decision_hash = _risk_decision_hash(decision, evaluation_json)
        instruction = MarketOrderInstruction(
            instrument=signal.instrument,
            signed_units=decision.signed_units,
            stop_loss_price=stop,
            client_extension_id=client_id,
            price_bound=price_bound,
        )
        now = self.clock()
        intent = PracticeOrderIntent(
            id=str(uuid.uuid4()),
            dedupe_key=dedupe_key,
            execution_mode="practice",
            account_hash=account_hash,
            instrument=signal.instrument,
            strategy_id=signal.strategy_id,
            strategy_version=signal.strategy_version,
            parameter_hash=signal.parameter_hash,
            signal_time=signal.bar_end_utc,
            signed_units=decision.signed_units,
            stop_loss_price=stop,
            estimated_loss=decision.estimated_total_loss,
            estimated_notional=abs(decision.signed_units)
            * (practice_context.notional_per_unit_account or Decimal("0")),
            estimated_margin=abs(decision.signed_units)
            * (practice_context.margin_per_unit_account or Decimal("0")),
            risk_policy_hash=decision.policy_hash,
            risk_snapshot_id=context.risk_snapshot_id,
            risk_decision_hash=risk_decision_hash,
            risk_evaluation_json=evaluation_json,
            state="created",
            client_extension_id=client_id,
            request_json=_canonical_json(
                {
                    "instrument": instruction.instrument,
                    "signed_units": format(instruction.signed_units, "f"),
                    "stop_loss_price": format(instruction.stop_loss_price, "f"),
                    "price_bound": format(instruction.price_bound, "f")
                    if instruction.price_bound is not None
                    else None,
                    "max_adverse_price_delta": format(context.max_adverse_price_delta, "f")
                    if context.max_adverse_price_delta is not None
                    else None,
                    "client_extension_id": instruction.client_extension_id,
                    "risk_reasons": [],
                    "risk_policy_hash": decision.policy_hash,
                    "risk_snapshot_hash": decision.risk_snapshot_hash,
                    "risk_snapshot_id": context.risk_snapshot_id,
                    "risk_decision_hash": risk_decision_hash,
                }
            ),
            created_at=now,
            updated_at=now,
        )
        _set_intent_state(intent, IntentState.RESERVED)
        session.add(intent)
        self._audit(
            session,
            "practice.intent_reserved",
            {
                "intent_id": intent.id,
                "strategy_id": signal.strategy_id,
                "instrument": signal.instrument,
                "state": intent.state,
                "risk_snapshot_id": context.risk_snapshot_id,
                "risk_decision_hash": risk_decision_hash,
            },
        )
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            raced = session.scalar(
                select(PracticeOrderIntent).where(
                    PracticeOrderIntent.execution_mode == "practice",
                    PracticeOrderIntent.account_hash == account_hash,
                    PracticeOrderIntent.dedupe_key == dedupe_key,
                )
            )
            if raced is not None:
                return raced
            raise
        coordinator.assert_held()
        current_control = session.get(
            PracticeRuntimeControl,
            practice_control_id(account_hash),
            populate_existing=True,
        )
        if (
            current_control is None
            or current_control.state != "armed"
            or current_control.generation != control_generation
            or not current_control.reconciliation_healthy
            or current_control.last_reconciled_at is None
            or _as_utc(current_control.last_reconciled_at) > self.clock()
            or self.clock() - _as_utc(current_control.last_reconciled_at) > RECONCILIATION_MAX_AGE
        ):
            _set_intent_state(intent, IntentState.BLOCKED)
            intent.error_code = "PRACTICE_NOT_READY_BEFORE_SEND"
            intent.updated_at = self.clock()
            self._audit(
                session,
                "practice.intent_blocked",
                {"intent_id": intent.id, "reason": intent.error_code},
            )
            session.commit()
            return intent
        _set_intent_state(intent, IntentState.SUBMITTING)
        intent.dispatch_cutoff_at = self.clock()
        intent.updated_at = intent.dispatch_cutoff_at
        self._audit(
            session,
            "practice.order_admitted",
            {
                "intent_id": intent.id,
                "dispatch_cutoff_at": intent.dispatch_cutoff_at.isoformat(),
                "generation": control_generation,
            },
        )
        session.commit()
        try:
            coordinator.assert_held()
            response = self.order_client.submit_market_order(instruction)
            coordinator.assert_held()
        except PracticeOrderRejected as exc:
            coordinator.assert_held()
            _set_intent_state(intent, IntentState.REJECTED)
            intent.error_code = f"BROKER_REJECTED_{exc.status_code}"
            intent.updated_at = self.clock()
            if current_control.state != "fault":
                current_control.state = "paused"
                current_control.latch_reason = "reconciliation_required"
            current_control.generation += 1
            current_control.reconciliation_healthy = False
            current_control.updated_at = self.clock()
            self._audit(
                session,
                "practice.order_rejected",
                {"intent_id": intent.id, "status": exc.status_code},
            )
            session.commit()
            return intent
        except PracticeOrderError as exc:
            if "coordinator" in str(exc).lower() or "lock" in str(exc).lower():
                raise PracticeOrderError("Practice outcome requires reconciliation") from None
            coordinator.assert_held()
            self._mark_unknown(session, intent, current_control)
            return intent
        except Exception:
            coordinator.assert_held()
            self._mark_unknown(session, intent, current_control)
            return intent
        try:
            self._apply_order_response(session, intent, current_control, response)
        except Exception:
            # A malformed ACK or illegal state transition after dispatch is not a
            # rejection. Keep the durable reservation and force reconciliation.
            session.rollback()
            coordinator.assert_held()
            recovered_intent = session.get(
                PracticeOrderIntent,
                intent.id,
                populate_existing=True,
            )
            recovered_control = session.get(
                PracticeRuntimeControl,
                practice_control_id(account_hash),
                populate_existing=True,
            )
            if recovered_intent is None or recovered_control is None:
                raise PracticeOrderError("Practice outcome requires reconciliation") from None
            if recovered_intent.state not in {
                IntentState.FILLED.value,
                IntentState.REJECTED.value,
                IntentState.CANCELLED.value,
                IntentState.EXPIRED.value,
                IntentState.BLOCKED.value,
            }:
                self._mark_unknown(session, recovered_intent, recovered_control)
            return recovered_intent
        return intent

    def reconcile(self, session: Session) -> PracticeReconciliationRecord:
        """Serialize read, replay, projection, and cursor advancement with admission."""
        with self._executor_lock(session, blocking=True) as lock:
            lock.assert_held()
            try:
                result = self._reconcile_under_lock(session)
            except Exception:
                session.rollback()
                lock.assert_held()
                self._persist_reconciliation_failure(session)
                raise PracticeOrderError(
                    "Practice reconciliation failed; entries remain blocked"
                ) from None
            lock.assert_held()
            return result

    def _persist_reconciliation_failure(self, session: Session) -> None:
        control = self._lock_control(session)
        try:
            now = self.clock()
        except Exception:
            now = datetime.now(UTC)
        if now.tzinfo is None:
            now = now.replace(tzinfo=UTC)
        try:
            account_hash = self._account_hash()
        except PracticeOrderError:
            account_hash = hashlib.sha256(b"practice-account-unavailable").hexdigest()
        cursor = control.last_transaction_id or "0"
        control.state = "fault"
        control.generation += 1
        control.reconciliation_healthy = False
        control.latch_reason = control.latch_reason or "reconciliation_failed"
        control.updated_at = now
        failure_hash = hashlib.sha256(
            f"reconciliation-failed:{account_hash}:{cursor}:{now.isoformat()}".encode()
        ).hexdigest()
        record = PracticeReconciliationRecord(
            id=str(uuid.uuid4()),
            execution_mode="practice",
            account_hash=account_hash,
            status="failed",
            last_transaction_id=cursor,
            snapshot_hash=failure_hash,
            discrepancy_codes_json='["RECONCILIATION_FAILED"]',
            created_at=now,
        )
        session.add(record)
        self._audit(
            session,
            "practice.reconciliation_failed",
            {"generation": control.generation, "reason": "RECONCILIATION_FAILED"},
        )
        session.commit()

    def _reconcile_under_lock(self, session: Session) -> PracticeReconciliationRecord:
        """Replay transactions and compare a stable broker snapshot before cursor advance."""
        self._require_read_configuration()
        if self.read_client is None:
            raise PracticeOrderError("Practice read-only client is unavailable")
        control = self._lock_control(session)
        account_hash = self._account_hash()
        if control.last_transaction_id is None:
            initial_state = self.read_client.get_account_state()
            if _has_open_account_state(initial_state):
                return self._record_reconciliation(
                    session,
                    control=control,
                    account_hash=account_hash,
                    state=initial_state,
                    transaction_id=initial_state.last_transaction_id,
                    transactions=(),
                    discrepancies=("INITIAL_ACCOUNT_NOT_EMPTY",),
                )
            return self._record_reconciliation(
                session,
                control=control,
                account_hash=account_hash,
                state=initial_state,
                transaction_id=initial_state.last_transaction_id,
                transactions=(),
                discrepancies=(),
                initialize_cursor=True,
            )

        page: PracticeTransactionsPage | None = None
        stable_state: PracticeAccountState | None = None
        for _ in range(STABLE_SNAPSHOT_ATTEMPTS):
            page = self.read_client.get_transactions_since(control.last_transaction_id)
            _validate_transaction_page(page, control.last_transaction_id)
            stable_state = self.read_client.get_account_state()
            if page.last_transaction_id == stable_state.last_transaction_id:
                break
        if (
            page is None
            or stable_state is None
            or page.last_transaction_id != stable_state.last_transaction_id
        ):
            control.state = "fault"
            control.generation += 1
            control.reconciliation_healthy = False
            control.latch_reason = "reconciliation_snapshot_unstable"
            control.updated_at = self.clock()
            session.commit()
            raise PracticeOrderError("Practice account changed during reconciliation")
        account_id = self._account_id()
        if any(transaction.account_id != account_id for transaction in page.transactions):
            control.state = "fault"
            control.generation += 1
            control.reconciliation_healthy = False
            control.latch_reason = "reconciliation_account_mismatch"
            control.updated_at = self.clock()
            session.commit()
            return self._record_reconciliation(
                session,
                control=control,
                account_hash=account_hash,
                state=stable_state,
                transaction_id=control.last_transaction_id,
                transactions=(),
                discrepancies=("ACCOUNT_MISMATCH",),
            )
        return self._record_reconciliation(
            session,
            control=control,
            account_hash=account_hash,
            state=stable_state,
            transaction_id=page.last_transaction_id,
            transactions=page.transactions,
            discrepancies=(),
            commit_cursor=True,
        )

    def recover_incomplete_intents(self, session: Session) -> int:
        """Recover only the active account; no submitting action is ever replayed."""
        account_hash = self._account_hash()
        intents = list(
            session.scalars(
                select(PracticeOrderIntent).where(
                    PracticeOrderIntent.execution_mode == "practice",
                    PracticeOrderIntent.account_hash == account_hash,
                    PracticeOrderIntent.state.in_(("reserved", "submitting")),
                )
            )
        )
        reductions = list(
            session.scalars(
                select(PracticeRiskReductionIntent).where(
                    PracticeRiskReductionIntent.execution_mode == "practice",
                    PracticeRiskReductionIntent.account_hash == account_hash,
                    PracticeRiskReductionIntent.state == "submitting",
                )
            )
        )
        if not intents and not reductions:
            return 0
        control = self.ensure_control(session)
        for intent in intents:
            if intent.state == "submitting":
                _set_intent_state(intent, IntentState.UNKNOWN)
                intent.error_code = "RECOVERED_SUBMISSION_UNKNOWN"
            else:
                _set_intent_state(intent, IntentState.BLOCKED)
                intent.error_code = "RECOVERED_BEFORE_SUBMISSION"
            intent.updated_at = self.clock()
        for reduction in reductions:
            reduction.state = "unknown"
            reduction.result_code = "RECOVERED_REDUCTION_UNKNOWN"
            reduction.updated_at = self.clock()
        control.state = "fault"
        control.generation += 1
        control.reconciliation_healthy = False
        control.latch_reason = "incomplete_intent_recovery"
        control.updated_at = self.clock()
        self._audit(
            session,
            "practice.incomplete_actions_recovered",
            {
                "order_count": len(intents),
                "reduction_count": len(reductions),
                "generation": control.generation,
            },
        )
        session.commit()
        return len(intents) + len(reductions)

    def _record_reconciliation(
        self,
        session: Session,
        *,
        control: PracticeRuntimeControl,
        account_hash: str,
        state: PracticeAccountState,
        transaction_id: str,
        transactions: tuple[BrokerTransaction, ...],
        discrepancies: tuple[str, ...],
        initialize_cursor: bool = False,
        commit_cursor: bool = False,
    ) -> PracticeReconciliationRecord:
        now = self.clock()
        issues = list(discrepancies)
        if not discrepancies:
            for transaction in transactions:
                intent = self._record_transaction(session, account_hash, transaction)
                if transaction.transaction_type not in RECONCILABLE_TRANSACTION_TYPES:
                    issues.append("UNRECONCILED_ACCOUNT_TRANSACTION")
                elif intent is None:
                    issues.append("UNATTRIBUTED_ACCOUNT_TRANSACTION")
            issues.extend(self._apply_snapshot(session, account_hash, state))
            issues.extend(
                self._account_financial_discrepancies(
                    control,
                    state,
                    transactions,
                    initialize_cursor=initialize_cursor,
                )
            )
        if issues:
            if control.state != "fault":
                control.state = "fault"
                control.latch_reason = "reconciliation_drift"
            elif control.latch_reason is None:
                control.latch_reason = "reconciliation_drift"
            control.generation += 1
            control.reconciliation_healthy = False
        else:
            control.reconciliation_healthy = True
            if control.state == "armed" and control.latch_reason == "reconciliation_required":
                control.state = "paused"
            if initialize_cursor or commit_cursor:
                control.last_transaction_id = transaction_id
            control.last_reconciled_at = now
            control.last_account_currency = state.currency
            control.last_account_balance = state.balance
            control.last_account_nav = state.nav
            control.last_account_unrealized_pl = state.unrealized_pl
            control.last_account_realized_pl = state.realized_pl
            control.last_account_financing = state.financing
            control.last_account_commission = state.commission
            control.last_account_guaranteed_fees = state.guaranteed_execution_fees
            control.last_account_margin_used = state.margin_used
            control.last_account_margin_available = state.margin_available
        control.updated_at = now
        snapshot_hash = hashlib.sha256(
            _canonical_json(state.model_dump(mode="json")).encode()
        ).hexdigest()
        record = PracticeReconciliationRecord(
            id=str(uuid.uuid4()),
            execution_mode="practice",
            account_hash=account_hash,
            status="drift" if issues else "clean",
            last_transaction_id=transaction_id,
            snapshot_hash=snapshot_hash,
            discrepancy_codes_json=_canonical_json(sorted(set(issues))),
            created_at=now,
        )
        session.add(record)
        self._audit(
            session,
            "practice.reconciled",
            {
                "status": record.status,
                "discrepancies": sorted(set(issues)),
                "reconciliation_id": record.id,
            },
        )
        session.commit()
        return record

    def _account_financial_discrepancies(
        self,
        control: PracticeRuntimeControl,
        state: PracticeAccountState,
        transactions: tuple[BrokerTransaction, ...],
        *,
        initialize_cursor: bool,
    ) -> list[str]:
        if initialize_cursor:
            return []
        baseline = (
            control.last_account_currency,
            control.last_account_balance,
            control.last_account_realized_pl,
            control.last_account_financing,
            control.last_account_commission,
            control.last_account_guaranteed_fees,
        )
        if any(value is None for value in baseline):
            return ["ACCOUNT_FINANCIAL_BASELINE_MISSING"]
        (
            baseline_currency,
            baseline_balance,
            baseline_realized_pl,
            baseline_financing,
            baseline_commission,
            baseline_guaranteed_fees,
        ) = baseline
        assert baseline_currency is not None
        assert baseline_balance is not None
        assert baseline_realized_pl is not None
        assert baseline_financing is not None
        assert baseline_commission is not None
        assert baseline_guaranteed_fees is not None
        if baseline_currency != state.currency:
            return ["ACCOUNT_CURRENCY_CHANGED"]

        fills = [
            transaction
            for transaction in transactions
            if transaction.transaction_type == "ORDER_FILL"
        ]
        if any(
            transaction.account_balance is None
            or transaction.realized_pl is None
            or transaction.financing is None
            or transaction.commission is None
            or transaction.guaranteed_execution_fee is None
            or transaction.half_spread_cost is None
            for transaction in fills
        ):
            return ["ORDER_FILL_FINANCIALS_INCOMPLETE"]

        expected_realized_pl = baseline_realized_pl + sum(
            (
                transaction.realized_pl
                for transaction in fills
                if transaction.realized_pl is not None
            ),
            Decimal("0"),
        )
        expected_financing = baseline_financing + sum(
            (transaction.financing for transaction in fills if transaction.financing is not None),
            Decimal("0"),
        )
        expected_commission = baseline_commission + sum(
            (transaction.commission for transaction in fills if transaction.commission is not None),
            Decimal("0"),
        )
        expected_guaranteed_fees = baseline_guaranteed_fees + sum(
            (
                transaction.guaranteed_execution_fee
                for transaction in fills
                if transaction.guaranteed_execution_fee is not None
            ),
            Decimal("0"),
        )
        expected_balance = fills[-1].account_balance if fills else baseline_balance
        issues: list[str] = []
        tolerance = Decimal("0.00000001")
        if expected_balance is None or abs(state.balance - expected_balance) > tolerance:
            issues.append("ACCOUNT_BALANCE_MISMATCH")
        if abs(state.realized_pl - expected_realized_pl) > tolerance:
            issues.append("ACCOUNT_REALIZED_PL_MISMATCH")
        if abs(state.financing - expected_financing) > tolerance:
            issues.append("ACCOUNT_FINANCING_MISMATCH")
        if abs(state.commission - expected_commission) > tolerance:
            issues.append("ACCOUNT_COMMISSION_MISMATCH")
        if abs(state.guaranteed_execution_fees - expected_guaranteed_fees) > tolerance:
            issues.append("ACCOUNT_GUARANTEED_FEES_MISMATCH")
        return issues

    def _record_transaction(
        self,
        session: Session,
        account_hash: str,
        transaction: BrokerTransaction,
    ) -> PracticeOrderIntent | None:
        existing = session.scalar(
            select(PracticeBrokerTransaction).where(
                PracticeBrokerTransaction.execution_mode == "practice",
                PracticeBrokerTransaction.account_hash == account_hash,
                PracticeBrokerTransaction.transaction_id == transaction.transaction_id,
            )
        )
        intent = None
        if transaction.client_extensions is not None:
            intent = session.scalar(
                select(PracticeOrderIntent).where(
                    PracticeOrderIntent.execution_mode == "practice",
                    PracticeOrderIntent.account_hash == account_hash,
                    PracticeOrderIntent.client_extension_id == transaction.client_extensions.id,
                )
            )
        if intent is None and transaction.order_id is not None:
            intent = session.scalar(
                select(PracticeOrderIntent).where(
                    PracticeOrderIntent.execution_mode == "practice",
                    PracticeOrderIntent.account_hash == account_hash,
                    PracticeOrderIntent.broker_order_id == transaction.order_id,
                )
            )
        if intent is None and transaction.order_id is not None:
            linked_trade = session.scalar(
                select(PracticeTradeProjection).where(
                    PracticeTradeProjection.execution_mode == "practice",
                    PracticeTradeProjection.account_hash == account_hash,
                    PracticeTradeProjection.stop_loss_order_id == transaction.order_id,
                )
            )
            if linked_trade is not None and linked_trade.intent_id is not None:
                intent = session.scalar(
                    select(PracticeOrderIntent).where(
                        PracticeOrderIntent.id == linked_trade.intent_id,
                        PracticeOrderIntent.execution_mode == "practice",
                        PracticeOrderIntent.account_hash == account_hash,
                    )
                )
        if intent is None and transaction.trade_id is not None:
            linked_trade = session.scalar(
                select(PracticeTradeProjection).where(
                    PracticeTradeProjection.execution_mode == "practice",
                    PracticeTradeProjection.account_hash == account_hash,
                    PracticeTradeProjection.broker_trade_id == transaction.trade_id,
                )
            )
            if linked_trade is not None and linked_trade.intent_id is not None:
                intent = session.scalar(
                    select(PracticeOrderIntent).where(
                        PracticeOrderIntent.id == linked_trade.intent_id,
                        PracticeOrderIntent.execution_mode == "practice",
                        PracticeOrderIntent.account_hash == account_hash,
                    )
                )
        if existing is not None:
            if (
                existing.transaction_type != transaction.transaction_type
                or existing.order_id != transaction.order_id
                or existing.event_json != _json_transaction(transaction)
            ):
                raise PracticeOrderError(
                    "Practice transaction identifier conflicts with stored event"
                )
            if existing.intent_id is not None:
                if intent is not None and intent.id != existing.intent_id:
                    raise PracticeOrderError("Practice transaction attribution changed")
                return session.scalar(
                    select(PracticeOrderIntent).where(
                        PracticeOrderIntent.id == existing.intent_id,
                        PracticeOrderIntent.execution_mode == "practice",
                        PracticeOrderIntent.account_hash == account_hash,
                    )
                )
        if existing is not None and intent is not None:
            existing.intent_id = intent.id
        if existing is None:
            session.add(
                PracticeBrokerTransaction(
                    id=str(uuid.uuid4()),
                    execution_mode="practice",
                    account_hash=account_hash,
                    transaction_id=transaction.transaction_id,
                    transaction_type=transaction.transaction_type,
                    order_id=transaction.order_id,
                    intent_id=intent.id if intent else None,
                    broker_time=transaction.time,
                    event_json=_json_transaction(transaction),
                    received_at=self.clock(),
                )
            )
        if intent is not None:
            if transaction.order_id:
                intent.broker_order_id = transaction.order_id
            elif transaction.transaction_type in CREATE_ORDER_TRANSACTION_TYPES:
                # OANDA documents orderCreateTransaction.id as the created order ID.
                intent.broker_order_id = transaction.transaction_id
            if transaction.request_id:
                intent.broker_request_id = transaction.request_id
            if transaction.transaction_type in CREATE_ORDER_TRANSACTION_TYPES:
                _set_intent_state(intent, IntentState.WORKING)
            elif transaction.transaction_type in {"ORDER_CANCEL", "ORDER_CANCEL_REJECT"}:
                if transaction.transaction_type == "ORDER_CANCEL":
                    _set_intent_state(intent, IntentState.CANCELLED)
            elif transaction.transaction_type == "ORDER_REJECT":
                _set_intent_state(intent, IntentState.REJECTED)
            elif transaction.transaction_type == "ORDER_FILL":
                if transaction.units is None or abs(transaction.units) != abs(intent.signed_units):
                    _set_intent_state(intent, IntentState.PART_FILLED)
                else:
                    _set_intent_state(intent, IntentState.FILLED)
                if transaction.trade_opened is not None:
                    intent.broker_trade_id = transaction.trade_opened.trade_id
            intent.last_transaction_id = transaction.transaction_id
            intent.updated_at = self.clock()
        self._apply_trade_events(session, account_hash, intent, transaction)
        return intent

    def _apply_trade_events(
        self,
        session: Session,
        account_hash: str,
        intent: PracticeOrderIntent | None,
        transaction: BrokerTransaction,
    ) -> None:
        if transaction.trade_opened is not None and intent is not None:
            opened = transaction.trade_opened
            if transaction.instrument is None or (
                opened.price is None and transaction.price is None
            ):
                return
            trade = session.scalar(
                select(PracticeTradeProjection).where(
                    PracticeTradeProjection.execution_mode == "practice",
                    PracticeTradeProjection.account_hash == account_hash,
                    PracticeTradeProjection.broker_trade_id == opened.trade_id,
                )
            )
            values = {
                "instrument": transaction.instrument,
                "signed_units": opened.units,
                "entry_price": opened.price or transaction.price,
                "stop_loss_order_id": opened.stop_loss_order_id,
                "state": "open",
                "updated_at": self.clock(),
            }
            if trade is None:
                session.add(
                    PracticeTradeProjection(
                        id=str(uuid.uuid4()),
                        execution_mode="practice",
                        account_hash=account_hash,
                        broker_trade_id=opened.trade_id,
                        intent_id=intent.id if intent else None,
                        **values,
                    )
                )
            else:
                for key, value in values.items():
                    setattr(trade, key, value)
        for closed in transaction.trades_closed:
            trade = session.scalar(
                select(PracticeTradeProjection).where(
                    PracticeTradeProjection.execution_mode == "practice",
                    PracticeTradeProjection.account_hash == account_hash,
                    PracticeTradeProjection.broker_trade_id == closed.trade_id,
                )
            )
            if trade is not None:
                trade.signed_units = Decimal("0")
                trade.state = "closed"
                trade.updated_at = self.clock()
        if transaction.transaction_type == "TRADE_CLOSE" and transaction.trade_id is not None:
            trade = session.scalar(
                select(PracticeTradeProjection).where(
                    PracticeTradeProjection.execution_mode == "practice",
                    PracticeTradeProjection.account_hash == account_hash,
                    PracticeTradeProjection.broker_trade_id == transaction.trade_id,
                )
            )
            if trade is not None:
                trade.signed_units = Decimal("0")
                trade.state = "closed"
                trade.updated_at = self.clock()
        if transaction.trade_reduced is not None:
            reduced = transaction.trade_reduced
            trade = session.scalar(
                select(PracticeTradeProjection).where(
                    PracticeTradeProjection.execution_mode == "practice",
                    PracticeTradeProjection.account_hash == account_hash,
                    PracticeTradeProjection.broker_trade_id == reduced.trade_id,
                )
            )
            if trade is not None:
                trade.state = "reduced"
                trade.updated_at = self.clock()

    def _apply_snapshot(
        self,
        session: Session,
        account_hash: str,
        state: PracticeAccountState,
    ) -> list[str]:
        issues: list[str] = []
        protective_order_ids = {
            trade.stop_loss_order_id
            for trade in state.trades
            if trade.state == "OPEN" and trade.stop_loss_order_id is not None
        }
        active_intents = list(
            session.scalars(
                select(PracticeOrderIntent).where(
                    PracticeOrderIntent.execution_mode == "practice",
                    PracticeOrderIntent.account_hash == account_hash,
                    PracticeOrderIntent.state.in_(
                        ("unknown", "submitting", "acknowledged", "working", "part_filled")
                    ),
                )
            )
        )
        local_orders = {
            intent.broker_order_id: intent
            for intent in active_intents
            if intent.broker_order_id is not None
        }
        remote_entry_orders: set[str] = set()
        seen_protective_orders: set[str] = set()
        for order in state.orders:
            if order.state not in {"PENDING", "TRIGGERED"}:
                continue
            if order.order_id in protective_order_ids:
                seen_protective_orders.add(order.order_id)
                if order.order_type != "STOP_LOSS":
                    issues.append("PROTECTIVE_ORDER_TYPE_MISMATCH")
                owners = [
                    trade
                    for trade in state.trades
                    if trade.state == "OPEN" and trade.stop_loss_order_id == order.order_id
                ]
                if len(owners) != 1 or order.trade_id != owners[0].trade_id:
                    issues.append("PROTECTIVE_STOP_TRADE_MISMATCH")
                if len(owners) == 1:
                    owner = owners[0]
                    nested_stop = owner.stop_loss_order
                    if (
                        order.instrument != owner.instrument
                        or order.price is None
                        or nested_stop is None
                        or nested_stop.order_id != order.order_id
                        or nested_stop.trade_id != owner.trade_id
                        or nested_stop.state != "PENDING"
                        or nested_stop.price != order.price
                    ):
                        issues.append("PROTECTIVE_STOP_CONTRACT_MISMATCH")
                    tracked_projection = session.scalar(
                        select(PracticeTradeProjection).where(
                            PracticeTradeProjection.execution_mode == "practice",
                            PracticeTradeProjection.account_hash == account_hash,
                            PracticeTradeProjection.broker_trade_id == owner.trade_id,
                        )
                    )
                    if tracked_projection is not None and tracked_projection.intent_id is not None:
                        source_intent = session.get(
                            PracticeOrderIntent,
                            tracked_projection.intent_id,
                        )
                        if source_intent is None or order.price != source_intent.stop_loss_price:
                            issues.append("PROTECTIVE_STOP_PRICE_MISMATCH")
                continue
            if order.order_type == "STOP_LOSS":
                issues.append("ORPHAN_PROTECTIVE_STOP")
                continue
            remote_entry_orders.add(order.order_id)
            if order.units is None:
                issues.append("OPEN_ORDER_MISSING_UNITS")
                continue
            if order.client_extensions is None or order.client_extensions.id is None:
                issues.append("UNATTRIBUTED_BROKER_ORDER")
                continue
            intent = session.scalar(
                select(PracticeOrderIntent).where(
                    PracticeOrderIntent.execution_mode == "practice",
                    PracticeOrderIntent.account_hash == account_hash,
                    PracticeOrderIntent.client_extension_id == order.client_extensions.id,
                )
            )
            if intent is None:
                issues.append("UNATTRIBUTED_BROKER_ORDER")
                continue
            intent.broker_order_id = order.order_id
            _set_intent_state(intent, IntentState.WORKING)
            intent.updated_at = self.clock()
            local_orders[order.order_id] = intent
        if remote_entry_orders != set(local_orders):
            issues.append("OPEN_ORDER_SET_MISMATCH")
        if protective_order_ids != seen_protective_orders:
            issues.append("PROTECTIVE_STOP_NOT_PRESENT")
        unresolved_unknown = session.scalar(
            select(func.count())
            .select_from(PracticeOrderIntent)
            .where(
                PracticeOrderIntent.execution_mode == "practice",
                PracticeOrderIntent.account_hash == account_hash,
                PracticeOrderIntent.state == "unknown",
            )
        )
        if unresolved_unknown:
            issues.append("UNRESOLVED_ORDER_REQUIRES_REVIEW")

        tracked_trades = list(
            session.scalars(
                select(PracticeTradeProjection).where(
                    PracticeTradeProjection.execution_mode == "practice",
                    PracticeTradeProjection.account_hash == account_hash,
                    PracticeTradeProjection.state.in_(("open", "reduced")),
                )
            )
        )
        local_trade_ids = {trade.broker_trade_id for trade in tracked_trades}
        remote_trade_ids: set[str] = set()
        for remote in state.trades:
            if remote.state != "OPEN":
                continue
            remote_trade_ids.add(remote.trade_id)
            tracked = next(
                (trade for trade in tracked_trades if trade.broker_trade_id == remote.trade_id),
                None,
            )
            if tracked is None:
                linked_intent = session.scalar(
                    select(PracticeOrderIntent).where(
                        PracticeOrderIntent.execution_mode == "practice",
                        PracticeOrderIntent.account_hash == account_hash,
                        PracticeOrderIntent.broker_trade_id == remote.trade_id,
                    )
                )
                if linked_intent is None:
                    issues.append("UNATTRIBUTED_BROKER_TRADE")
                    continue
                tracked = PracticeTradeProjection(
                    id=str(uuid.uuid4()),
                    execution_mode="practice",
                    account_hash=account_hash,
                    broker_trade_id=remote.trade_id,
                    intent_id=linked_intent.id,
                    instrument=remote.instrument,
                    signed_units=remote.current_units,
                    entry_price=remote.price,
                    stop_loss_order_id=remote.stop_loss_order_id,
                    state="open",
                    updated_at=self.clock(),
                )
                session.add(tracked)
                tracked_trades.append(tracked)
                local_trade_ids.add(remote.trade_id)
            tracked.instrument = remote.instrument
            tracked.signed_units = remote.current_units
            tracked.entry_price = remote.price
            tracked.stop_loss_order_id = remote.stop_loss_order_id
            tracked.state = "open"
            tracked.updated_at = self.clock()
            if remote.stop_loss_order_id is None:
                issues.append("OPEN_TRADE_MISSING_STOP")
        if remote_trade_ids != local_trade_ids:
            issues.append("OPEN_TRADE_SET_MISMATCH")
        local_by_instrument: dict[str, Decimal] = {}
        for trade in tracked_trades:
            local_by_instrument[trade.instrument] = (
                local_by_instrument.get(trade.instrument, Decimal("0")) + trade.signed_units
            )
        local_by_instrument = {
            instrument: units for instrument, units in local_by_instrument.items() if units != 0
        }
        positions_by_instrument = {
            position.instrument: position.long.units + position.short.units
            for position in state.positions
        }
        positions_by_instrument = {
            instrument: units for instrument, units in positions_by_instrument.items() if units != 0
        }
        if local_by_instrument != positions_by_instrument:
            issues.append("POSITION_NET_EXPOSURE_MISMATCH")
        # Net exposure alone cannot detect offsetting long and short trades.
        local_gross: dict[str, tuple[Decimal, Decimal]] = {}
        for trade in tracked_trades:
            long, short = local_gross.get(trade.instrument, (Decimal("0"), Decimal("0")))
            local_gross[trade.instrument] = (
                long + max(trade.signed_units, Decimal("0")),
                short + min(trade.signed_units, Decimal("0")),
            )
        remote_gross = {
            position.instrument: (position.long.units, position.short.units)
            for position in state.positions
            if position.long.units != 0 or position.short.units != 0
        }
        if local_gross != remote_gross:
            issues.append("POSITION_GROSS_EXPOSURE_MISMATCH")
        if len({position.instrument for position in state.positions}) != len(state.positions):
            issues.append("DUPLICATE_POSITION_INSTRUMENT")
        return issues

    def _apply_order_response(
        self,
        session: Session,
        intent: PracticeOrderIntent,
        control: PracticeRuntimeControl,
        response: PracticeOrderResponse,
    ) -> None:
        transactions = _response_transactions(response)
        related = set(response.related_transaction_ids)
        observed = {transaction.transaction_id for transaction in transactions}
        if (
            not transactions
            or len(observed) != len(transactions)
            or not related
            or not observed.issubset(related)
        ):
            self._mark_unknown(session, intent, control)
            return
        account_id = self._account_id()
        if any(transaction.account_id != account_id for transaction in transactions):
            self._mark_unknown(session, intent, control)
            return
        create = response.order_create_transaction
        fill = response.order_fill_transaction
        rejected = response.order_reject_transaction or response.order_reissue_reject_transaction
        cancel = response.order_cancel_transaction
        if create is not None:
            extensions = create.client_extensions
            if (
                create.transaction_type not in CREATE_ORDER_TRANSACTION_TYPES
                or extensions is None
                or extensions.id != intent.client_extension_id
            ):
                self._mark_unknown(session, intent, control)
                return
        if rejected is not None:
            extensions = rejected.client_extensions
            if (
                fill is not None
                or extensions is None
                or extensions.id != intent.client_extension_id
            ):
                self._mark_unknown(session, intent, control)
                return
        if cancel is not None and (
            create is None
            or cancel.order_id != create.transaction_id
            or cancel.transaction_type != "ORDER_CANCEL"
        ):
            self._mark_unknown(session, intent, control)
            return
        if fill is not None:
            if (
                create is None
                or fill.transaction_type != "ORDER_FILL"
                or fill.order_id != create.transaction_id
                or fill.instrument != intent.instrument
                or fill.units is None
                or fill.units == 0
                or fill.units * intent.signed_units <= 0
                or abs(fill.units) > abs(intent.signed_units)
                or fill.price is None
            ):
                self._mark_unknown(session, intent, control)
                return
            try:
                request = json.loads(intent.request_json)
                price_bound = Decimal(str(request["price_bound"]))
                stop_price = Decimal(str(request["stop_loss_price"]))
            except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                self._mark_unknown(session, intent, control)
                return
            if (
                (fill.units > 0 and fill.price > price_bound)
                or (fill.units < 0 and fill.price < price_bound)
                or (fill.units > 0 and stop_price >= fill.price)
                or (fill.units < 0 and stop_price <= fill.price)
                or fill.trade_opened is None
                or fill.trade_opened.units != fill.units
                or (fill.trade_opened.price is not None and fill.trade_opened.price != fill.price)
                or fill.trade_opened.stop_loss_order_id is None
                or fill.trades_closed
                or fill.trade_reduced is not None
            ):
                self._mark_unknown(session, intent, control)
                return
        for transaction in transactions:
            self._record_transaction(session, intent.account_hash, transaction)
        intent.last_transaction_id = response.last_transaction_id
        if rejected is not None:
            _set_intent_state(intent, IntentState.REJECTED)
            intent.error_code = "BROKER_ORDER_REJECTED"
        elif cancel is not None and fill is not None:
            _set_intent_state(intent, IntentState.PART_FILLED)
            intent.error_code = "UNEXPECTED_PARTIAL_FILL"
            control.state = "fault"
            control.latch_reason = "unexpected_partial_fill"
        elif fill is not None:
            fill_units = fill.units
            opened_trade = fill.trade_opened
            if fill_units is None or opened_trade is None:
                self._mark_unknown(session, intent, control)
                return
            if abs(fill_units) != abs(intent.signed_units):
                _set_intent_state(intent, IntentState.PART_FILLED)
                intent.error_code = "UNEXPECTED_PARTIAL_FILL"
                control.state = "fault"
                control.latch_reason = "unexpected_partial_fill"
            else:
                _set_intent_state(intent, IntentState.FILLED)
                intent.broker_trade_id = opened_trade.trade_id
        elif cancel is not None:
            _set_intent_state(intent, IntentState.CANCELLED)
        else:
            self._mark_unknown(session, intent, control)
            return
        if create is not None:
            intent.broker_order_id = create.order_id or create.transaction_id
            intent.broker_request_id = create.request_id
        intent.updated_at = self.clock()
        control.state = "paused" if control.state != "fault" else "fault"
        control.generation += 1
        control.reconciliation_healthy = False
        control.latch_reason = control.latch_reason or "reconciliation_required"
        control.updated_at = self.clock()
        self._audit(
            session,
            "practice.order_outcome_recorded",
            {"intent_id": intent.id, "state": intent.state},
        )
        session.commit()

    def _mark_unknown(
        self,
        session: Session,
        intent: PracticeOrderIntent,
        control: PracticeRuntimeControl,
    ) -> None:
        _set_intent_state(intent, IntentState.UNKNOWN)
        intent.error_code = "PRACTICE_SUBMISSION_UNCERTAIN"
        intent.updated_at = self.clock()
        control.state = "fault"
        control.generation += 1
        control.reconciliation_healthy = False
        control.latch_reason = "unknown_submission"
        control.updated_at = self.clock()
        self._audit(session, "practice.order_unknown", {"intent_id": intent.id})
        session.commit()

    def _persist_blocked(
        self,
        session: Session,
        *,
        signal: Signal,
        context: RiskContext,
        instrument: InstrumentSpec,
        dedupe_key: str,
        account_hash: str,
        reason: str,
        reserved_intents: tuple[PracticeOrderIntent, ...] = (),
    ) -> PracticeOrderIntent:
        now = self.clock()
        snapshot_id = context.risk_snapshot_id
        if (
            snapshot_id is not None
            and session.scalar(
                select(PracticeRiskSnapshotRecord.id).where(
                    PracticeRiskSnapshotRecord.id == snapshot_id,
                    PracticeRiskSnapshotRecord.execution_mode == "practice",
                    PracticeRiskSnapshotRecord.account_hash == account_hash,
                )
            )
            is None
        ):
            snapshot_id = None
        evaluation_json = _risk_evaluation_json(context, reserved_intents)
        decision_hash = _blocked_decision_hash(context, reason, evaluation_json)
        intent = PracticeOrderIntent(
            id=str(uuid.uuid4()),
            dedupe_key=dedupe_key,
            execution_mode="practice",
            account_hash=account_hash,
            instrument=signal.instrument,
            strategy_id=signal.strategy_id,
            strategy_version=signal.strategy_version,
            parameter_hash=signal.parameter_hash,
            signal_time=signal.bar_end_utc,
            signed_units=Decimal("0"),
            stop_loss_price=Decimal("0"),
            estimated_loss=Decimal("0"),
            estimated_notional=Decimal("0"),
            estimated_margin=Decimal("0"),
            risk_policy_hash=self.risk_engine.policy.policy_hash,
            risk_snapshot_id=snapshot_id,
            risk_decision_hash=decision_hash,
            risk_evaluation_json=evaluation_json,
            state="created",
            client_extension_id=hashlib.sha256(dedupe_key.encode()).hexdigest()[:32],
            request_json=_canonical_json(
                {
                    "instrument": signal.instrument,
                    "strategy_id": signal.strategy_id,
                    "strategy_version": signal.strategy_version,
                    "signal_time": signal.bar_end_utc.isoformat(),
                    "blocked_reason": reason,
                    "price_observed": format(context.price, "f"),
                    "metadata_precision": instrument.display_precision,
                    "risk_snapshot_hash": context.risk_snapshot_hash,
                    "risk_snapshot_id": snapshot_id,
                    "risk_decision_hash": decision_hash,
                }
            ),
            error_code=_safe_error_code(reason),
            created_at=now,
            updated_at=now,
        )
        _set_intent_state(intent, IntentState.BLOCKED)
        session.add(intent)
        self._audit(
            session,
            "practice.intent_blocked",
            {
                "intent_id": intent.id,
                "strategy_id": signal.strategy_id,
                "instrument": signal.instrument,
                "reason": _safe_error_code(reason),
                "risk_snapshot_id": snapshot_id,
                "risk_decision_hash": decision_hash,
            },
        )
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            existing = session.scalar(
                select(PracticeOrderIntent).where(
                    PracticeOrderIntent.execution_mode == "practice",
                    PracticeOrderIntent.account_hash == account_hash,
                    PracticeOrderIntent.dedupe_key == dedupe_key,
                )
            )
            if existing is not None:
                return existing
            raise
        return intent

    def _active_reservations(
        self,
        session: Session,
        account_hash: str,
    ) -> list[PracticeOrderIntent]:
        return list(
            session.scalars(
                select(PracticeOrderIntent)
                .where(
                    PracticeOrderIntent.execution_mode == "practice",
                    PracticeOrderIntent.account_hash == account_hash,
                    PracticeOrderIntent.state.in_(ACTIVE_RESERVATION_STATES),
                )
                .with_for_update()
            )
        )

    def _daily_attempts(self, session: Session, account_hash: str, now: datetime) -> int:
        start = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        return int(
            session.scalar(
                select(func.count())
                .select_from(PracticeOrderIntent)
                .where(
                    PracticeOrderIntent.execution_mode == "practice",
                    PracticeOrderIntent.account_hash == account_hash,
                    PracticeOrderIntent.created_at >= start,
                    PracticeOrderIntent.state.in_(UTC_DAY_ATTEMPT_STATES),
                )
            )
            or 0
        )

    def _require_read_configuration(self) -> None:
        if (
            self.settings.execution_mode != "practice"
            or not self.settings.practice_credentials_configured
        ):
            raise PracticeOrderError("Practice read configuration is unavailable")

    def _require_submission_configuration(self, session: Session) -> None:
        # Only an explicit test-only injected transport may cross this code path.
        # The production OANDA transport is never allowed to submit from this
        # service, regardless of environment toggles or broker credentials.
        dialect = session.get_bind().dialect.name
        is_test_transport = (
            self.settings.app_env == "test"
            and getattr(self.order_client, "test_only_transport", False) is True
        )
        test_database_allowed = (dialect == "sqlite" and self.allow_sqlite_for_tests) or (
            dialect == "postgresql" and self.allow_test_submission
        )
        if not is_test_transport or not test_database_allowed:
            raise PracticeOrderError("Practice submission disabled pending safety acceptance")
        if self.settings.execution_mode != "practice":
            raise PracticeOrderError("Practice orders require Practice mode")
        if not self.settings.broker_order_submission_enabled:
            raise PracticeOrderError("Practice order submission is disabled")
        if not self.settings.practice_order_submission_approved:
            raise PracticeOrderError("Practice order submission lacks owner approval")
        if not self.settings.practice_account_is_dedicated:
            raise PracticeOrderError("A dedicated Practice account is required")
        if not self.settings.practice_client_extensions_supported:
            raise PracticeOrderError("Practice order correlation is not verified")
        if not self.settings.owner_auth_configured or any(
            not isinstance(value, SecretStr)
            for value in (
                self.settings.session_secret,
                self.settings.owner_password_hash,
            )
        ):
            raise PracticeOrderError("Owner authentication is not configured")
        if not isinstance(
            self.settings.database_url, SecretStr
        ) or not self.settings.database_url.get_secret_value().startswith(
            ("postgres://", "postgresql://", "postgresql+psycopg://")
        ):
            raise PracticeOrderError("Practice order submission requires PostgreSQL")
        if self.order_client is None or any(
            not isinstance(value, SecretStr)
            for value in (
                self.settings.oanda_practice_token,
                self.settings.oanda_practice_account_id,
            )
        ):
            raise PracticeOrderError("Practice order client is not configured")
        if dialect != "postgresql" and not (dialect == "sqlite" and self.allow_sqlite_for_tests):
            raise PracticeOrderError("Practice order submission requires PostgreSQL")

    def _account_id(self) -> str:
        if not isinstance(self.settings.oanda_practice_account_id, SecretStr):
            raise PracticeOrderError("Practice account is not configured")
        return self.settings.oanda_practice_account_id.get_secret_value()

    def _account_hash(self) -> str:
        account_hash = practice_account_hash(self.settings)
        if account_hash is None:
            raise PracticeOrderError("Stable Practice account identity is unavailable")
        return account_hash


def _response_transactions(response: PracticeOrderResponse) -> tuple[BrokerTransaction, ...]:
    return tuple(
        transaction
        for transaction in (
            response.order_create_transaction,
            response.order_fill_transaction,
            response.order_cancel_transaction,
            response.order_reject_transaction,
            response.order_reissue_transaction,
            response.order_reissue_reject_transaction,
        )
        if transaction is not None
    )


def _validate_transaction_page(page: PracticeTransactionsPage, cursor: str) -> None:
    try:
        cursor_value = int(cursor)
        page_cursor = int(page.last_transaction_id)
        transaction_values = [int(transaction.transaction_id) for transaction in page.transactions]
    except (TypeError, ValueError):
        raise PracticeOrderError("Practice transaction cursor is invalid") from None
    if (
        page_cursor < cursor_value
        or transaction_values != sorted(set(transaction_values))
        or any(value <= cursor_value or value > page_cursor for value in transaction_values)
        or (not transaction_values and page_cursor != cursor_value)
    ):
        raise PracticeOrderError("Practice transaction page is incomplete or out of order")


def _has_open_account_state(state: PracticeAccountState) -> bool:
    open_orders = any(order.state in {"PENDING", "TRIGGERED"} for order in state.orders)
    open_trades = any(trade.state == "OPEN" for trade in state.trades)
    nonzero_positions = any(
        position.long.units != 0 or position.short.units != 0 for position in state.positions
    )
    return open_orders or open_trades or nonzero_positions


def _safe_error_code(value: str) -> str:
    allowed = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_,.-")
    safe = "".join(character for character in value.upper() if character in allowed)
    return safe[:64] or "BLOCKED"


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
