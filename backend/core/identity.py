"""Stable, non-reversible account identity for database scoping."""

from __future__ import annotations

import hashlib
import hmac

from backend.core.config import Settings


def stable_account_hash(account_id: str, identity_key: str) -> str:
    key = identity_key.encode("utf-8")
    message = b"oanda-forex-lab:practice-account:v1:" + account_id.encode("utf-8")
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def practice_account_hash(settings: Settings) -> str | None:
    account_id = settings.oanda_practice_account_id
    identity_key = settings.practice_account_hash_key
    if account_id is None or identity_key is None:
        return None
    return stable_account_hash(
        account_id.get_secret_value(),
        identity_key.get_secret_value(),
    )


def practice_control_id(account_hash: str) -> str:
    return f"practice:{account_hash}"
