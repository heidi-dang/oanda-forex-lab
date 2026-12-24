"""Deterministic Practice order lifecycle transition rules."""

from __future__ import annotations

from enum import StrEnum


class IntentState(StrEnum):
    CREATED = "created"
    BLOCKED = "blocked"
    RESERVED = "reserved"
    SUBMITTING = "submitting"
    ACKNOWLEDGED = "acknowledged"
    UNKNOWN = "unknown"
    REJECTED = "rejected"
    WORKING = "working"
    PART_FILLED = "part_filled"
    FILLED = "filled"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


class InvalidIntentTransition(ValueError):
    """Raised when an execution intent attempts an illegal state change."""


_ALLOWED: dict[IntentState, frozenset[IntentState]] = {
    IntentState.CREATED: frozenset({IntentState.BLOCKED, IntentState.RESERVED}),
    IntentState.BLOCKED: frozenset(),
    IntentState.RESERVED: frozenset({IntentState.BLOCKED, IntentState.SUBMITTING}),
    IntentState.SUBMITTING: frozenset(
        {
            IntentState.ACKNOWLEDGED,
            IntentState.UNKNOWN,
            IntentState.REJECTED,
            IntentState.WORKING,
            IntentState.PART_FILLED,
            IntentState.FILLED,
            IntentState.CANCELLED,
        }
    ),
    IntentState.ACKNOWLEDGED: frozenset(
        {
            IntentState.UNKNOWN,
            IntentState.REJECTED,
            IntentState.WORKING,
            IntentState.PART_FILLED,
            IntentState.FILLED,
            IntentState.CANCELLED,
            IntentState.EXPIRED,
        }
    ),
    IntentState.UNKNOWN: frozenset(
        {
            IntentState.REJECTED,
            IntentState.WORKING,
            IntentState.PART_FILLED,
            IntentState.FILLED,
            IntentState.CANCELLED,
            IntentState.EXPIRED,
        }
    ),
    IntentState.WORKING: frozenset(
        {
            IntentState.UNKNOWN,
            IntentState.PART_FILLED,
            IntentState.FILLED,
            IntentState.CANCELLED,
            IntentState.EXPIRED,
        }
    ),
    IntentState.PART_FILLED: frozenset(
        {
            IntentState.UNKNOWN,
            IntentState.FILLED,
            IntentState.CANCELLED,
        }
    ),
    IntentState.FILLED: frozenset(),
    IntentState.REJECTED: frozenset(),
    IntentState.CANCELLED: frozenset(),
    IntentState.EXPIRED: frozenset(),
}


def transition_state(current: IntentState | str, target: IntentState | str) -> IntentState:
    """Return the next state or fail closed on an illegal lifecycle transition."""
    try:
        source = IntentState(current)
        destination = IntentState(target)
    except ValueError as exc:
        raise InvalidIntentTransition("Unknown order lifecycle state") from exc
    if source == destination:
        return source
    if destination not in _ALLOWED[source]:
        raise InvalidIntentTransition(
            f"Illegal order lifecycle transition: {source.value} -> {destination.value}"
        )
    return destination
