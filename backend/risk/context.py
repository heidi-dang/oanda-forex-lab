"""Server-only construction of risk contexts from scoped risk snapshots."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from hashlib import sha256
from typing import Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from backend.domain.signals import Signal
from backend.risk.engine import RiskContext, RiskPolicy

_HASH_PATTERN = re.compile(r"^[a-f0-9]{64}$")


class RiskSnapshotSource(BaseModel):
    """Immutable inputs assembled by trusted backend repositories and adapters.

    This is deliberately not an API request contract. Its producer must read
    account/control/ledger state on the server inside one consistent
    transaction and attach observations from the configured read-only source.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    snapshot_id: str = Field(min_length=1, max_length=64)
    scope_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    account_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    captured_at: AwareDatetime
    reconciled_at: AwareDatetime
    control_generation: int = Field(ge=0)
    control_state: Literal["paused", "armed", "fault"]
    submission_authorized: bool
    approved_instrument: str
    strategy_id: str
    strategy_version: str
    parameter_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    risk_policy_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    strategy_frozen: bool
    risk_policy_approved: bool
    g1_passed: bool = False
    g1_evidence_hash: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    g2_passed: bool = False
    g2_evidence_hash: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    context_inputs: RiskContext

    @model_validator(mode="after")
    def require_evidence_for_passed_gates(self) -> RiskSnapshotSource:
        if self.g1_passed != (self.g1_evidence_hash is not None):
            raise ValueError("G1 passage must bind verified evidence")
        if self.g2_passed != (self.g2_evidence_hash is not None):
            raise ValueError("G2 passage must bind verified evidence")
        return self

    @field_validator("captured_at", "reconciled_at")
    @classmethod
    def normalize_utc(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)


def build_authoritative_practice_context(
    snapshot: RiskSnapshotSource,
    *,
    signal: Signal,
    expected_scope_hash: str,
    expected_account_hash: str,
    policy: RiskPolicy,
    now: datetime,
) -> RiskContext:
    """Bind a strategy signal to one scoped, versioned server risk snapshot."""
    if not _HASH_PATTERN.fullmatch(expected_scope_hash) or not _HASH_PATTERN.fullmatch(
        expected_account_hash
    ):
        raise ValueError("Risk scope identifiers must be stable SHA-256 digests")
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Risk context clock must be timezone-aware")
    evaluated_at = now.astimezone(UTC)

    canonical = json.dumps(
        snapshot.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
    )
    canonical_bytes = canonical.encode("utf-8")
    snapshot_hash = sha256(canonical_bytes).hexdigest()
    strategy_conflict = (
        snapshot.strategy_id != signal.strategy_id
        or snapshot.strategy_version != signal.strategy_version
        or snapshot.parameter_hash != signal.parameter_hash
        or snapshot.approved_instrument != signal.instrument
        or snapshot.risk_policy_hash != policy.policy_hash
        or not snapshot.strategy_frozen
        or not snapshot.risk_policy_approved
        or snapshot.context_inputs.signal != signal
    )
    context_inputs = snapshot.context_inputs
    bound_context = context_inputs.model_copy(
        update={
            "signal": signal,
            "execution_mode": "practice",
            "local_research_run": False,
            "practice_submission_authorized": snapshot.submission_authorized,
            "paused": snapshot.control_state != "armed",
            "now": evaluated_at,
            "account_matches": (
                snapshot.scope_hash == expected_scope_hash
                and snapshot.account_hash == expected_account_hash
            ),
            "instrument_allowed": (
                context_inputs.instrument_allowed
                and snapshot.approved_instrument == signal.instrument
            ),
            "strategy_conflict": context_inputs.strategy_conflict or strategy_conflict,
            "g1_passed": snapshot.g1_passed,
            "g2_passed": snapshot.g2_passed,
            "risk_snapshot_id": snapshot.snapshot_id,
            "risk_scope_hash": snapshot.scope_hash,
            "risk_account_hash": snapshot.account_hash,
            "risk_snapshot_hash": snapshot_hash,
            "risk_snapshot_payload": canonical,
            "risk_control_state": snapshot.control_state,
            "strategy_frozen": snapshot.strategy_frozen,
            "risk_policy_approved": snapshot.risk_policy_approved,
            "risk_snapshot_at": snapshot.captured_at,
            "reconciliation_at": snapshot.reconciled_at,
            "control_generation": snapshot.control_generation,
        }
    )
    return bound_context.model_copy(
        update={"risk_context_binding_hash": risk_context_binding_hash(bound_context)}
    )


def risk_context_binding_hash(context: RiskContext) -> str:
    """Hash every evaluated context field so later caller mutation is detectable."""
    canonical = json.dumps(
        context.model_dump(mode="json", exclude={"risk_context_binding_hash"}),
        sort_keys=True,
        separators=(",", ":"),
    )
    return sha256(canonical.encode("utf-8")).hexdigest()
