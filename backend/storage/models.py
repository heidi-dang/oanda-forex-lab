"""Durable owner-session records. Raw session tokens are never stored."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class AuthSession(Base):
    __tablename__ = "auth_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_key: Mapped[str] = mapped_column(String(32), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class OwnerCredential(Base):
    __tablename__ = "owner_credentials"
    __table_args__ = (
        CheckConstraint("owner_key = 'owner'", name="ck_owner_credentials_single_owner"),
    )

    owner_key: Mapped[str] = mapped_column(String(32), primary_key=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class LoginAttempt(Base):
    __tablename__ = "login_attempts"

    key_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    window_started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    attempt_count: Mapped[int] = mapped_column(nullable=False, default=0)


class MarketCandleRecord(Base):
    __tablename__ = "market_candles"
    __table_args__ = (
        Index("ix_market_candles_series_time", "instrument", "granularity", "candle_time"),
    )

    instrument: Mapped[str] = mapped_column(String(16), primary_key=True)
    granularity: Mapped[str] = mapped_column(String(8), primary_key=True)
    candle_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    source: Mapped[str] = mapped_column(String(32), primary_key=True)
    alignment_timezone: Mapped[str] = mapped_column(String(64), primary_key=True)
    bid_open: Mapped[Decimal | None] = mapped_column(Numeric(24, 12))
    bid_high: Mapped[Decimal | None] = mapped_column(Numeric(24, 12))
    bid_low: Mapped[Decimal | None] = mapped_column(Numeric(24, 12))
    bid_close: Mapped[Decimal | None] = mapped_column(Numeric(24, 12))
    ask_open: Mapped[Decimal | None] = mapped_column(Numeric(24, 12))
    ask_high: Mapped[Decimal | None] = mapped_column(Numeric(24, 12))
    ask_low: Mapped[Decimal | None] = mapped_column(Numeric(24, 12))
    ask_close: Mapped[Decimal | None] = mapped_column(Numeric(24, 12))
    mid_open: Mapped[Decimal | None] = mapped_column(Numeric(24, 12))
    mid_high: Mapped[Decimal | None] = mapped_column(Numeric(24, 12))
    mid_low: Mapped[Decimal | None] = mapped_column(Numeric(24, 12))
    mid_close: Mapped[Decimal | None] = mapped_column(Numeric(24, 12))
    volume: Mapped[int] = mapped_column(Integer, nullable=False)
    complete: Mapped[bool] = mapped_column(Boolean, nullable=False)
    dataset_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class DatasetManifestRecord(Base):
    __tablename__ = "dataset_manifests"

    dataset_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    instrument: Mapped[str] = mapped_column(String(16), nullable=False)
    granularity: Mapped[str] = mapped_column(String(8), nullable=False)
    candle_count: Mapped[int] = mapped_column(Integer, nullable=False)
    start_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    end_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    price_components: Mapped[str] = mapped_column(String(3), nullable=False)
    alignment_timezone: Mapped[str] = mapped_column(String(64), nullable=False)
    quality_status: Mapped[str] = mapped_column(String(24), nullable=False, default="validated")
    quality_flags_json: Mapped[str] = mapped_column(Text, nullable=False)
    calendar_version: Mapped[str] = mapped_column(String(64), nullable=False)
    calendar_definition_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class DatasetCandleRecord(Base):
    """Immutable candle observations scoped to one content-addressed dataset."""

    __tablename__ = "dataset_candles"
    __table_args__ = (Index("ix_dataset_candles_time", "candle_time"),)

    dataset_hash: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("dataset_manifests.dataset_hash", ondelete="RESTRICT"),
        primary_key=True,
    )
    candle_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    bid_open: Mapped[Decimal | None] = mapped_column(Numeric(24, 12))
    bid_high: Mapped[Decimal | None] = mapped_column(Numeric(24, 12))
    bid_low: Mapped[Decimal | None] = mapped_column(Numeric(24, 12))
    bid_close: Mapped[Decimal | None] = mapped_column(Numeric(24, 12))
    ask_open: Mapped[Decimal | None] = mapped_column(Numeric(24, 12))
    ask_high: Mapped[Decimal | None] = mapped_column(Numeric(24, 12))
    ask_low: Mapped[Decimal | None] = mapped_column(Numeric(24, 12))
    ask_close: Mapped[Decimal | None] = mapped_column(Numeric(24, 12))
    mid_open: Mapped[Decimal | None] = mapped_column(Numeric(24, 12))
    mid_high: Mapped[Decimal | None] = mapped_column(Numeric(24, 12))
    mid_low: Mapped[Decimal | None] = mapped_column(Numeric(24, 12))
    mid_close: Mapped[Decimal | None] = mapped_column(Numeric(24, 12))
    volume: Mapped[int] = mapped_column(Integer, nullable=False)
    complete: Mapped[bool] = mapped_column(Boolean, nullable=False)


class ResearchExperimentRecord(Base):
    __tablename__ = "research_experiments"
    __table_args__ = (
        CheckConstraint(
            "state IN ('development', 'frozen', 'released', 'retired')",
            name="ck_research_experiment_state",
        ),
        UniqueConstraint("id", "owner_key", name="uq_research_experiment_id_owner"),
        Index("ix_research_experiments_owner_state", "owner_key", "state", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_key: Mapped[str] = mapped_column(String(32), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="development")
    dataset_hash: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("dataset_manifests.dataset_hash", ondelete="RESTRICT"),
        nullable=False,
    )
    strategy_id: Mapped[str] = mapped_column(String(64), nullable=False)
    strategy_version: Mapped[str] = mapped_column(String(32), nullable=False)
    strategy_parameter_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    risk_policy_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    costs_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    code_revision: Mapped[str | None] = mapped_column(String(40))
    implementation_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    dependency_lock_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    configuration_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    configuration_json: Mapped[str] = mapped_column(Text, nullable=False)
    trial_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    frozen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    holdout_released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ResearchTrialRecord(Base):
    __tablename__ = "research_trials"
    __table_args__ = (
        UniqueConstraint("experiment_id", "trial_number", name="uq_research_trial_number"),
        UniqueConstraint("job_id", name="uq_research_trial_job"),
        CheckConstraint(
            "state IN ('started', 'succeeded', 'failed', 'cancelled')",
            name="ck_research_trial_state",
        ),
        Index("ix_research_trials_experiment_created", "experiment_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    experiment_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("research_experiments.id", ondelete="RESTRICT"), nullable=False
    )
    job_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("research_jobs.id", ondelete="RESTRICT")
    )
    trial_number: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="started")
    input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    report_id: Mapped[str | None] = mapped_column(String(64))
    error_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class HoldoutReleaseRecord(Base):
    __tablename__ = "holdout_releases"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    experiment_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("research_experiments.id", ondelete="RESTRICT"),
        nullable=False,
        unique=True,
    )
    owner_key: Mapped[str] = mapped_column(String(32), nullable=False)
    auth_session_id: Mapped[str] = mapped_column(String(36), nullable=False)
    authenticated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    released_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ResearchExperimentEventRecord(Base):
    __tablename__ = "research_experiment_events"
    __table_args__ = (
        Index("ix_research_experiment_events_experiment_time", "experiment_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    experiment_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("research_experiments.id", ondelete="RESTRICT"), nullable=False
    )
    actor_owner_key: Mapped[str] = mapped_column(String(32), nullable=False)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    context_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PracticeRuntimeControl(Base):
    __tablename__ = "practice_runtime_control"
    __table_args__ = (
        UniqueConstraint(
            "execution_mode",
            "account_hash",
            name="uq_practice_control_mode_account",
        ),
        CheckConstraint("execution_mode = 'practice'", name="ck_practice_control_mode"),
        CheckConstraint(
            "state IN ('paused', 'armed', 'fault')",
            name="ck_practice_control_state",
        ),
    )

    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    execution_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="practice")
    account_hash: Mapped[str | None] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="paused")
    generation: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    latch_reason: Mapped[str | None] = mapped_column(String(64))
    last_transaction_id: Mapped[str | None] = mapped_column(String(64))
    last_reconciled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reconciliation_healthy: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    last_account_currency: Mapped[str | None] = mapped_column(String(3))
    last_account_balance: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    last_account_nav: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    last_account_unrealized_pl: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    last_account_realized_pl: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    last_account_financing: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    last_account_commission: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    last_account_guaranteed_fees: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    last_account_margin_used: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    last_account_margin_available: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PracticeRiskSnapshotRecord(Base):
    __tablename__ = "practice_risk_snapshots"
    __table_args__ = (
        CheckConstraint("execution_mode = 'practice'", name="ck_practice_risk_snapshot_mode"),
        CheckConstraint(
            "control_state IN ('paused', 'armed', 'fault')",
            name="ck_practice_risk_snapshot_control_state",
        ),
        Index("ix_practice_risk_snapshots_account_time", "account_hash", "captured_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    execution_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="practice")
    scope_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    account_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    snapshot_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    control_generation: Mapped[int] = mapped_column(Integer, nullable=False)
    control_state: Mapped[str] = mapped_column(String(16), nullable=False)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reconciled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    instrument: Mapped[str] = mapped_column(String(16), nullable=False)
    strategy_id: Mapped[str] = mapped_column(String(64), nullable=False)
    strategy_version: Mapped[str] = mapped_column(String(32), nullable=False)
    parameter_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    risk_policy_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    strategy_frozen: Mapped[bool] = mapped_column(Boolean, nullable=False)
    risk_policy_approved: Mapped[bool] = mapped_column(Boolean, nullable=False)
    nav: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    day_start_nav: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    high_water_nav_adjusted: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    cumulative_external_flows: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    daily_external_flows: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    open_and_reserved_stop_risk: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    gross_notional: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    current_margin: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    current_position_units: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    current_position_instrument: Mapped[str | None] = mapped_column(String(16))
    open_positions: Mapped[int] = mapped_column(Integer, nullable=False)
    order_attempts_today: Mapped[int] = mapped_column(Integer, nullable=False)
    consecutive_losses: Mapped[int] = mapped_column(Integer, nullable=False)
    quote_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    price: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    spread: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    quote_to_account_rate: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    source_context_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PracticeOrderIntent(Base):
    __tablename__ = "practice_order_intents"
    __table_args__ = (
        CheckConstraint("execution_mode = 'practice'", name="ck_practice_intent_mode"),
        CheckConstraint(
            "state IN ('created', 'blocked', 'reserved', 'submitting', 'acknowledged', "
            "'unknown', 'rejected', 'working', 'part_filled', 'filled', 'cancelled', 'expired')",
            name="ck_practice_intent_state",
        ),
        Index("ix_practice_intents_account_hash", "account_hash"),
        Index("ix_practice_intents_state_created", "state", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    dedupe_key: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    execution_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="practice")
    account_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    instrument: Mapped[str] = mapped_column(String(16), nullable=False)
    strategy_id: Mapped[str] = mapped_column(String(64), nullable=False)
    strategy_version: Mapped[str] = mapped_column(String(32), nullable=False)
    parameter_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    signal_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    signed_units: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    stop_loss_price: Mapped[Decimal] = mapped_column(Numeric(24, 12), nullable=False)
    estimated_loss: Mapped[Decimal] = mapped_column(Numeric(24, 12), nullable=False)
    estimated_notional: Mapped[Decimal] = mapped_column(Numeric(24, 12), nullable=False)
    estimated_margin: Mapped[Decimal] = mapped_column(Numeric(24, 12), nullable=False)
    risk_policy_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False, default="created")
    client_extension_id: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    broker_order_id: Mapped[str | None] = mapped_column(String(64))
    broker_trade_id: Mapped[str | None] = mapped_column(String(64))
    broker_request_id: Mapped[str | None] = mapped_column(String(64))
    last_transaction_id: Mapped[str | None] = mapped_column(String(64))
    risk_snapshot_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("practice_risk_snapshots.id", ondelete="RESTRICT"),
    )
    risk_decision_hash: Mapped[str | None] = mapped_column(String(64))
    risk_evaluation_json: Mapped[str | None] = mapped_column(Text)
    request_json: Mapped[str] = mapped_column(Text, nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(64))
    dispatch_cutoff_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PracticeBrokerTransaction(Base):
    __tablename__ = "practice_broker_transactions"
    __table_args__ = (
        CheckConstraint("execution_mode = 'practice'", name="ck_practice_transaction_mode"),
        UniqueConstraint(
            "account_hash", "transaction_id", name="uq_practice_transaction_account_id"
        ),
        Index("ix_practice_transactions_intent", "intent_id", "received_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    execution_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="practice")
    account_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    transaction_id: Mapped[str] = mapped_column(String(64), nullable=False)
    transaction_type: Mapped[str] = mapped_column(String(48), nullable=False)
    order_id: Mapped[str | None] = mapped_column(String(64))
    intent_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("practice_order_intents.id", ondelete="RESTRICT"),
    )
    broker_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    event_json: Mapped[str] = mapped_column(Text, nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PracticeTradeProjection(Base):
    __tablename__ = "practice_trade_projections"
    __table_args__ = (
        CheckConstraint("execution_mode = 'practice'", name="ck_practice_trade_mode"),
        CheckConstraint(
            "state IN ('open', 'closed', 'reduced')",
            name="ck_practice_trade_state",
        ),
        UniqueConstraint("account_hash", "broker_trade_id", name="uq_practice_trade_account_id"),
        Index("ix_practice_trade_account_state", "account_hash", "state"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    execution_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="practice")
    account_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    broker_trade_id: Mapped[str] = mapped_column(String(64), nullable=False)
    stop_loss_order_id: Mapped[str | None] = mapped_column(String(64))
    intent_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("practice_order_intents.id", ondelete="RESTRICT"),
    )
    instrument: Mapped[str] = mapped_column(String(16), nullable=False)
    signed_units: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    entry_price: Mapped[Decimal] = mapped_column(Numeric(24, 12), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="open")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PracticeReconciliationRecord(Base):
    __tablename__ = "practice_reconciliation_records"
    __table_args__ = (
        CheckConstraint("execution_mode = 'practice'", name="ck_practice_reconciliation_mode"),
        CheckConstraint(
            "status IN ('clean', 'drift', 'failed')",
            name="ck_practice_reconciliation_status",
        ),
        Index("ix_practice_reconciliation_account_time", "account_hash", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    execution_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="practice")
    account_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    last_transaction_id: Mapped[str] = mapped_column(String(64), nullable=False)
    snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    discrepancy_codes_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PracticeRiskReductionIntent(Base):
    __tablename__ = "practice_risk_reduction_intents"
    __table_args__ = (
        CheckConstraint("execution_mode = 'practice'", name="ck_practice_reduction_mode"),
        CheckConstraint(
            "action IN ('cancel_order', 'close_trade', 'flatten')",
            name="ck_practice_reduction_action",
        ),
        CheckConstraint(
            "state IN ('previewed', 'submitting', 'completed', 'partial', 'unknown', 'expired')",
            name="ck_practice_reduction_state",
        ),
        UniqueConstraint(
            "account_hash",
            "idempotency_key_hash",
            name="uq_practice_reduction_account_idempotency",
        ),
        Index("ix_practice_reduction_account_created", "account_hash", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    execution_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="practice")
    account_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    action: Mapped[str] = mapped_column(String(24), nullable=False)
    idempotency_key_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    plan_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    plan_json: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    dispatch_cutoff_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (
        Index("ix_audit_events_created_at", "created_at"),
        Index("ix_audit_events_account_created", "account_hash", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    actor: Mapped[str] = mapped_column(String(24), nullable=False)
    event_type: Mapped[str] = mapped_column(String(48), nullable=False)
    request_id: Mapped[str] = mapped_column(String(36), nullable=False)
    context_json: Mapped[str] = mapped_column(Text, nullable=False)
    account_hash: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AlertMonitorStateRecord(Base):
    """Latest observed safety state and monitor heartbeat."""

    __tablename__ = "alert_monitor_state"
    __table_args__ = (
        CheckConstraint(
            "observed_state IN ('available', 'unavailable')",
            name="ck_alert_monitor_observed_state",
        ),
    )

    component: Mapped[str] = mapped_column(String(48), primary_key=True)
    observed_state: Mapped[str] = mapped_column(String(24), nullable=False)
    generation: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    last_observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AlertEventRecord(Base):
    """Idempotent, bounded-retry notification outbox event."""

    __tablename__ = "alert_events"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_alert_events_idempotency_key"),
        CheckConstraint(
            "event_type IN ('worker_unavailable', 'worker_recovered', 'delivery_test')",
            name="ck_alert_events_type",
        ),
        CheckConstraint(
            "delivery_state IN ('pending', 'sending', 'delivered', 'failed')",
            name="ck_alert_events_delivery_state",
        ),
        CheckConstraint("attempt_count >= 0", name="ck_alert_events_attempt_count"),
        Index("ix_alert_events_due", "delivery_state", "next_attempt_at", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    component: Mapped[str] = mapped_column(String(48), nullable=False)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    delivery_state: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error_code: Mapped[str | None] = mapped_column(String(48))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class StrategyVersionRecord(Base):
    """Immutable, content-addressed strategy definition owned by one workspace."""

    __tablename__ = "strategy_versions"
    __table_args__ = (
        UniqueConstraint(
            "owner_key", "strategy_id", "semantic_version", name="uq_strategy_owner_version"
        ),
        UniqueConstraint("id", "owner_key", name="uq_strategy_id_owner"),
        CheckConstraint("length(content_hash) = 64", name="ck_strategy_content_hash"),
        Index("ix_strategy_versions_owner_created", "owner_key", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_key: Mapped[str] = mapped_column(String(32), nullable=False)
    strategy_id: Mapped[str] = mapped_column(String(64), nullable=False)
    semantic_version: Mapped[str] = mapped_column(String(32), nullable=False)
    parameters_json: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    approved: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class RiskPolicyVersionRecord(Base):
    """Immutable, content-addressed hard-cap policy definition."""

    __tablename__ = "risk_policy_versions"
    __table_args__ = (
        UniqueConstraint(
            "owner_key", "policy_id", "semantic_version", name="uq_risk_policy_owner_version"
        ),
        UniqueConstraint("id", "owner_key", name="uq_risk_policy_id_owner"),
        CheckConstraint("length(content_hash) = 64", name="ck_risk_policy_content_hash"),
        Index("ix_risk_policy_versions_owner_created", "owner_key", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_key: Mapped[str] = mapped_column(String(32), nullable=False)
    policy_id: Mapped[str] = mapped_column(String(64), nullable=False)
    semantic_version: Mapped[str] = mapped_column(String(32), nullable=False)
    policy_json: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    approved: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ResearchJobRecord(Base):
    """Durable, simulation-only job with an expiring worker lease."""

    __tablename__ = "research_jobs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["experiment_id", "owner_key"],
            ["research_experiments.id", "research_experiments.owner_key"],
            ondelete="RESTRICT",
            name="fk_research_job_experiment_owner",
        ),
        UniqueConstraint(
            "owner_key",
            "execution_mode",
            "idempotency_key_hash",
            name="uq_research_job_owner_mode_idempotency",
        ),
        UniqueConstraint("id", "owner_key", "execution_mode", name="uq_research_job_scope"),
        CheckConstraint("execution_mode = 'simulation'", name="ck_research_job_mode"),
        CheckConstraint("account_hash IS NULL", name="ck_research_job_no_broker_account"),
        CheckConstraint(
            "state IN ('queued', 'running', 'cancel_requested', "
            "'succeeded', 'failed', 'cancelled')",
            name="ck_research_job_state",
        ),
        CheckConstraint("progress >= 0 AND progress <= 100", name="ck_research_job_progress"),
        CheckConstraint("attempt >= 0 AND lease_epoch >= 0", name="ck_research_job_lease"),
        Index(
            "ix_research_jobs_owner_mode_state_created",
            "owner_key",
            "execution_mode",
            "state",
            "created_at",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_key: Mapped[str] = mapped_column(String(32), nullable=False)
    execution_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="simulation")
    account_hash: Mapped[str | None] = mapped_column(String(64))
    experiment_id: Mapped[str] = mapped_column(String(36), nullable=False)
    idempotency_key_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False, default="queued")
    progress: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    stage: Mapped[str] = mapped_column(String(48), nullable=False, default="queued")
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lease_owner: Mapped[str | None] = mapped_column(String(64))
    lease_epoch: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ResearchReportRecord(Base):
    """Immutable report manifest published only by a successful job."""

    __tablename__ = "research_reports"
    __table_args__ = (
        ForeignKeyConstraint(
            ["job_id", "owner_key", "execution_mode"],
            ["research_jobs.id", "research_jobs.owner_key", "research_jobs.execution_mode"],
            ondelete="RESTRICT",
            name="fk_research_report_job_scope",
        ),
        UniqueConstraint("job_id", name="uq_research_report_job"),
        UniqueConstraint(
            "id",
            "owner_key",
            "execution_mode",
            name="uq_research_report_scope",
        ),
        CheckConstraint("execution_mode = 'simulation'", name="ck_research_report_mode"),
        CheckConstraint(
            "holdout_state IN ('sealed', 'released', 'not_applicable')",
            name="ck_research_report_holdout_state",
        ),
        Index("ix_research_reports_owner_created", "owner_key", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    job_id: Mapped[str] = mapped_column(String(36), nullable=False)
    owner_key: Mapped[str] = mapped_column(String(32), nullable=False)
    execution_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="simulation")
    manifest_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    artifact_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    metrics_json: Mapped[str] = mapped_column(Text, nullable=False)
    holdout_state: Mapped[str] = mapped_column(String(24), nullable=False, default="sealed")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PaperPortfolioRecord(Base):
    """Owner-scoped local paper portfolio, separate from Practice broker state."""

    __tablename__ = "paper_portfolios"
    __table_args__ = (
        ForeignKeyConstraint(
            ["strategy_version_id", "owner_key"],
            ["strategy_versions.id", "strategy_versions.owner_key"],
            ondelete="RESTRICT",
            name="fk_paper_portfolio_strategy_owner",
        ),
        ForeignKeyConstraint(
            ["risk_policy_version_id", "owner_key"],
            ["risk_policy_versions.id", "risk_policy_versions.owner_key"],
            ondelete="RESTRICT",
            name="fk_paper_portfolio_policy_owner",
        ),
        ForeignKeyConstraint(
            ["research_report_id", "owner_key", "execution_mode"],
            [
                "research_reports.id",
                "research_reports.owner_key",
                "research_reports.execution_mode",
            ],
            ondelete="RESTRICT",
            name="fk_paper_portfolio_research_report_scope",
        ),
        UniqueConstraint(
            "owner_key", "execution_mode", "portfolio_key", name="uq_paper_portfolio_scope_key"
        ),
        UniqueConstraint("id", "owner_key", "execution_mode", name="uq_paper_portfolio_scope"),
        CheckConstraint("execution_mode = 'simulation'", name="ck_paper_portfolio_mode"),
        CheckConstraint("account_hash IS NULL", name="ck_paper_portfolio_no_broker_account"),
        CheckConstraint("state IN ('paused', 'running', 'fault')", name="ck_paper_portfolio_state"),
        CheckConstraint("initial_balance > 0", name="ck_paper_portfolio_balance"),
        CheckConstraint(
            "generation >= 0 AND last_event_seq >= 0",
            name="ck_paper_portfolio_cursor",
        ),
        CheckConstraint(
            "replay_event_count >= last_event_seq",
            name="ck_paper_portfolio_replay_cursor",
        ),
        Index(
            "ix_paper_portfolios_owner_mode_state_updated",
            "owner_key",
            "execution_mode",
            "state",
            "updated_at",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_key: Mapped[str] = mapped_column(String(32), nullable=False)
    execution_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="simulation")
    account_hash: Mapped[str | None] = mapped_column(String(64))
    portfolio_key: Mapped[str] = mapped_column(String(64), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    initial_balance: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="paused")
    generation: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    dataset_hash: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("dataset_manifests.dataset_hash", ondelete="RESTRICT"),
        nullable=False,
    )
    strategy_version_id: Mapped[str] = mapped_column(String(36), nullable=False)
    risk_policy_version_id: Mapped[str] = mapped_column(String(36), nullable=False)
    research_report_id: Mapped[str | None] = mapped_column(String(36))
    case_key: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    replay_event_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_event_seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PaperLedgerEventRecord(Base):
    """Append-only synthetic fills, fees, marks, and portfolio cash-flow events."""

    __tablename__ = "paper_ledger_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["portfolio_id", "owner_key", "execution_mode"],
            [
                "paper_portfolios.id",
                "paper_portfolios.owner_key",
                "paper_portfolios.execution_mode",
            ],
            ondelete="RESTRICT",
            name="fk_paper_event_portfolio_scope",
        ),
        UniqueConstraint("portfolio_id", "sequence", name="uq_paper_event_sequence"),
        UniqueConstraint("portfolio_id", "source_event_id", name="uq_paper_event_source"),
        CheckConstraint("execution_mode = 'simulation'", name="ck_paper_event_mode"),
        CheckConstraint("sequence > 0", name="ck_paper_event_sequence"),
        CheckConstraint(
            "event_type IN ('intent', 'fill', 'fee', 'financing', "
            "'external_flow', 'mark', 'risk_breach')",
            name="ck_paper_event_type",
        ),
        Index(
            "ix_paper_events_scope_sequence",
            "owner_key",
            "execution_mode",
            "portfolio_id",
            "sequence",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    portfolio_id: Mapped[str] = mapped_column(String(36), nullable=False)
    owner_key: Mapped[str] = mapped_column(String(32), nullable=False)
    execution_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="simulation")
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    source_event_id: Mapped[str] = mapped_column(String(64), nullable=False)
    event_type: Mapped[str] = mapped_column(String(24), nullable=False)
    instrument: Mapped[str | None] = mapped_column(String(16))
    signed_units: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    price: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    conversion_rate: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    fee: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    financing: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    external_flow: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    intent_id: Mapped[str | None] = mapped_column(String(36))
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)


class PaperAuditEventRecord(Base):
    """Append-only owner-scoped local-paper lifecycle audit event."""

    __tablename__ = "paper_audit_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["portfolio_id", "owner_key", "execution_mode"],
            [
                "paper_portfolios.id",
                "paper_portfolios.owner_key",
                "paper_portfolios.execution_mode",
            ],
            ondelete="RESTRICT",
            name="fk_paper_audit_portfolio_scope",
        ),
        CheckConstraint("execution_mode = 'simulation'", name="ck_paper_audit_mode"),
        CheckConstraint(
            "event_type IN ('created', 'started', 'paused', 'replay_completed', 'replay_fault')",
            name="ck_paper_audit_event_type",
        ),
        Index(
            "ix_paper_audit_scope_time",
            "owner_key",
            "execution_mode",
            "portfolio_id",
            "created_at",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    portfolio_id: Mapped[str] = mapped_column(String(36), nullable=False)
    owner_key: Mapped[str] = mapped_column(String(32), nullable=False)
    execution_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="simulation")
    generation: Mapped[int] = mapped_column(Integer, nullable=False)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    request_id: Mapped[str] = mapped_column(String(36), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PaperPositionLotRecord(Base):
    """Rebuildable lot projection tied to a particular paper portfolio."""

    __tablename__ = "paper_position_lots"
    __table_args__ = (
        ForeignKeyConstraint(
            ["portfolio_id", "owner_key", "execution_mode"],
            [
                "paper_portfolios.id",
                "paper_portfolios.owner_key",
                "paper_portfolios.execution_mode",
            ],
            ondelete="RESTRICT",
            name="fk_paper_lot_portfolio_scope",
        ),
        UniqueConstraint("portfolio_id", "lot_id", name="uq_paper_lot_portfolio_id"),
        CheckConstraint("execution_mode = 'simulation'", name="ck_paper_lot_mode"),
        CheckConstraint("remaining_units <> 0", name="ck_paper_lot_remaining_units"),
        CheckConstraint("last_event_seq >= 0", name="ck_paper_lot_event_seq"),
        Index("ix_paper_lots_scope_instrument", "owner_key", "execution_mode", "instrument"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    portfolio_id: Mapped[str] = mapped_column(String(36), nullable=False)
    owner_key: Mapped[str] = mapped_column(String(32), nullable=False)
    execution_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="simulation")
    lot_id: Mapped[str] = mapped_column(String(36), nullable=False)
    instrument: Mapped[str] = mapped_column(String(16), nullable=False)
    remaining_units: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    entry_price: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_event_seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class PaperEquitySnapshotRecord(Base):
    """Rebuildable financial projection stamped with its ledger cursor and source mark."""

    __tablename__ = "paper_equity_snapshots"
    __table_args__ = (
        ForeignKeyConstraint(
            ["portfolio_id", "owner_key", "execution_mode"],
            [
                "paper_portfolios.id",
                "paper_portfolios.owner_key",
                "paper_portfolios.execution_mode",
            ],
            ondelete="RESTRICT",
            name="fk_paper_equity_portfolio_scope",
        ),
        UniqueConstraint("portfolio_id", "event_seq", name="uq_paper_equity_cursor"),
        CheckConstraint("execution_mode = 'simulation'", name="ck_paper_equity_mode"),
        CheckConstraint("event_seq >= 0", name="ck_paper_equity_event_seq"),
        Index("ix_paper_equity_scope_time", "owner_key", "execution_mode", "captured_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    portfolio_id: Mapped[str] = mapped_column(String(36), nullable=False)
    owner_key: Mapped[str] = mapped_column(String(32), nullable=False)
    execution_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="simulation")
    event_seq: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    balance: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    nav: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    unrealized: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    margin_used: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    high_water_nav: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    source_mark_id: Mapped[str | None] = mapped_column(String(64))
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PaperRiskDecisionRecord(Base):
    """Immutable, ledger-cursor-bound local paper risk decision evidence."""

    __tablename__ = "paper_risk_decisions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["portfolio_id", "owner_key", "execution_mode"],
            [
                "paper_portfolios.id",
                "paper_portfolios.owner_key",
                "paper_portfolios.execution_mode",
            ],
            ondelete="RESTRICT",
            name="fk_paper_risk_portfolio_scope",
        ),
        ForeignKeyConstraint(
            ["risk_policy_version_id", "owner_key"],
            ["risk_policy_versions.id", "risk_policy_versions.owner_key"],
            ondelete="RESTRICT",
            name="fk_paper_risk_policy_owner",
        ),
        UniqueConstraint("portfolio_id", "snapshot_hash", name="uq_paper_risk_snapshot"),
        CheckConstraint("execution_mode = 'simulation'", name="ck_paper_risk_mode"),
        CheckConstraint(
            "decision IN ('approved', 'rejected', 'risk_reducing')",
            name="ck_paper_risk_decision",
        ),
        CheckConstraint("event_seq >= 0 AND generation >= 0", name="ck_paper_risk_cursor"),
        Index("ix_paper_risk_scope_time", "owner_key", "execution_mode", "observed_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    portfolio_id: Mapped[str] = mapped_column(String(36), nullable=False)
    owner_key: Mapped[str] = mapped_column(String(32), nullable=False)
    execution_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="simulation")
    generation: Mapped[int] = mapped_column(Integer, nullable=False)
    event_seq: Mapped[int] = mapped_column(Integer, nullable=False)
    risk_policy_version_id: Mapped[str] = mapped_column(String(36), nullable=False)
    snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    decision: Mapped[str] = mapped_column(String(24), nullable=False)
    reason_codes_json: Mapped[str] = mapped_column(Text, nullable=False)
    signed_units: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
