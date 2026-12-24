from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def isolate_application_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep offline tests from reading workspace secrets or connecting to its DB."""
    for name in (
        "APP_ENV",
        "EXECUTION_MODE",
        "TRADING_STARTUP_STATE",
        "BROKER_ORDER_SUBMISSION_ENABLED",
        "PRACTICE_ORDER_SUBMISSION_APPROVED",
        "PRACTICE_ACCOUNT_IS_DEDICATED",
        "PRACTICE_CLIENT_EXTENSIONS_SUPPORTED",
        "OANDA_PRACTICE_TOKEN",
        "OANDA_PRACTICE_ACCOUNT_ID",
        "DATABASE_URL",
        "SESSION_SECRET",
        "OWNER_PASSWORD_HASH",
        "APP_PUBLIC_ORIGIN",
        "LOG_LEVEL",
    ):
        monkeypatch.delenv(name, raising=False)
