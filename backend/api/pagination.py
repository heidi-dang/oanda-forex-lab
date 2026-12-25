"""Signed, scope-bound keyset pagination cursors for private APIs."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException

from backend.core.config import Settings


@dataclass(frozen=True)
class PagePosition:
    timestamp: datetime
    item_id: str


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _filter_hash(filters: dict[str, Any]) -> str:
    canonical = json.dumps(filters, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return _digest(canonical)


def _utc(timestamp: datetime) -> datetime:
    if timestamp.tzinfo is None:
        return timestamp.replace(tzinfo=UTC)
    return timestamp.astimezone(UTC)


def _cursor_secret(settings: Settings) -> bytes:
    if settings.session_secret is None:
        raise HTTPException(status_code=503, detail="Secure pagination is unavailable")
    return settings.session_secret.get_secret_value().encode("utf-8")


def decode_page_cursor(
    cursor: str | None,
    *,
    settings: Settings,
    scope: str,
    resource: str,
    filters: dict[str, Any],
) -> PagePosition | None:
    if cursor is None:
        return None
    try:
        if len(cursor) > 2048 or cursor.count(".") != 1:
            raise ValueError
        encoded_payload, encoded_signature = cursor.split(".", maxsplit=1)
        payload_bytes = _decode(encoded_payload)
        signature = _decode(encoded_signature)
        expected = hmac.new(
            _cursor_secret(settings),
            payload_bytes,
            hashlib.sha256,
        ).digest()
        if not hmac.compare_digest(signature, expected):
            raise ValueError
        payload = json.loads(payload_bytes)
        if (
            not isinstance(payload, dict)
            or payload.get("version") != 1
            or payload.get("scope") != _digest(scope)
            or payload.get("resource") != resource
            or payload.get("filters") != _filter_hash(filters)
            or not isinstance(payload.get("id"), str)
            or not isinstance(payload.get("timestamp"), str)
            or not 1 <= len(payload["id"]) <= 128
        ):
            raise ValueError
        timestamp = datetime.fromisoformat(payload["timestamp"])
        if timestamp.tzinfo is None:
            raise ValueError
        return PagePosition(timestamp=_utc(timestamp), item_id=payload["id"])
    except (ValueError, TypeError, KeyError, binascii.Error, json.JSONDecodeError):
        raise HTTPException(
            status_code=422,
            detail="Page cursor is invalid for this query",
        ) from None


def encode_page_cursor(
    *,
    settings: Settings,
    scope: str,
    resource: str,
    filters: dict[str, Any],
    timestamp: datetime,
    item_id: str,
) -> str:
    payload = json.dumps(
        {
            "version": 1,
            "scope": _digest(scope),
            "resource": resource,
            "filters": _filter_hash(filters),
            "timestamp": _utc(timestamp).isoformat(timespec="microseconds"),
            "id": item_id,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    signature = hmac.new(
        _cursor_secret(settings),
        payload,
        hashlib.sha256,
    ).digest()
    return f"{_encode(payload)}.{_encode(signature)}"
