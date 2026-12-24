"""Server-only construction of risk contexts from scoped risk snapshots."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from hashlib import sha256
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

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
    context_inputs: RiskContext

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
    ).encode("utf-8")
    snapshot_hash = sha256(canonical).hexdigest()
    strategy_conflict = (
        snapshot.strategy_id != signal.strategy_id
        or snapshot.strategy_version != signal.strategy_version
        or snapshot.parameter_hash != signal.parameter_hash
        or snapshot.approved_instrument != signal.instrument
        or snapshot.risk_policy_hash != policy.policy_hash
        or snapshot.context_inputs.signal != signal
    )
    context_inputs = snapshot.context_inputs
    return context_inputs.model_copy(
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
            "risk_snapshot_hash": snapshot_hash,
            "risk_snapshot_at": snapshot.captured_at,
            "reconciliation_at": snapshot.reconciled_at,
            "control_generation": snapshot.control_generation,
        }
    )
