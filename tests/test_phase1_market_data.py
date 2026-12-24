from __future__ import annotations

import json
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.brokers import oanda_read_only
from backend.brokers.oanda_read_only import (
    MAX_CANDLE_COUNT,
    AccountReference,
    PracticeAPIError,
    PracticeReadOnlyClient,
)
from backend.core.config import Settings
from backend.market_data.ingest import MarketDataError, parse_candle_batch, persist_candle_batch
from backend.storage.models import (
    Base,
    DatasetManifestRecord,
    MarketCandleRecord,
)

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "phase1"
FAKE_TOKEN = "synthetic-test-value-not-a-broker-credential"
FAKE_ACCOUNT_ID = "111-222-3333333-444"


def load_fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))


def make_client(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    account_id: str = FAKE_ACCOUNT_ID,
    sleeper: Callable[[float], None] = lambda _: None,
) -> PracticeReadOnlyClient:
    settings = Settings(
        _env_file=None,
        execution_mode="practice",
        oanda_practice_token=FAKE_TOKEN,
        oanda_practice_account_id=account_id,
    )
    return PracticeReadOnlyClient(
        settings,
        transport=httpx.MockTransport(handler),
        sleeper=sleeper,
        monotonic=lambda: 100.0,
        random_value=lambda: 0.0,
    )


def test_practice_reads_use_only_fixed_https_host_and_get_methods() -> None:
    requests: list[httpx.Request] = []
    fixtures = {
        "/v3/accounts": load_fixture("accounts.json"),
        f"/v3/accounts/{FAKE_ACCOUNT_ID}": load_fixture("account_snapshot.json"),
        f"/v3/accounts/{FAKE_ACCOUNT_ID}/instruments": load_fixture("instruments.json"),
        "/v3/instruments/EUR_USD/candles": load_fixture("candles.json"),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=fixtures[request.url.path])

    with make_client(handler) as client:
        assert client.verify_configured_account().id == FAKE_ACCOUNT_ID
        snapshot = client.get_account_snapshot()
        instruments = client.get_instruments()
        batch = client.fetch_candles("EUR_USD", "M15", count=2)

    assert snapshot.currency == "AUD"
    assert snapshot.balance == Decimal("10000.00")
    assert snapshot.last_transaction_id == "9001"
    assert [item.name for item in instruments] == ["EUR_USD", "AUD_USD", "USD_JPY"]
    assert instruments[2].pip_location == -2
    assert instruments[2].display_precision == 3
    assert batch.source == "oanda_practice"
    assert len(batch.candles) == 2
    assert batch.candles[1].complete is False
    assert batch.candles[0].bid is not None
    assert batch.candles[0].bid.close == Decimal("1.10050")
    assert all(request.method == "GET" for request in requests)
    assert all(request.url.scheme == "https" for request in requests)
    assert all(request.url.host == "api-fxpractice.oanda.com" for request in requests)
    assert all(request.headers["authorization"] == f"Bearer {FAKE_TOKEN}" for request in requests)
    candle_request = requests[-1]
    assert candle_request.url.params["price"] == "MBA"
    assert candle_request.url.params["count"] == "2"
    assert candle_request.url.params["alignmentTimezone"] == "UTC"


def test_adapter_has_no_redirect_following_and_does_not_echo_error_body() -> None:
    requests: list[httpx.Request] = []
    secret_sentinel = "synthetic-error-body-sentinel"

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            302,
            headers={"Location": "https://api-fxtrade.oanda.com/v3/accounts"},
            text=secret_sentinel,
        )

    with make_client(handler) as client:
        assert client._client.follow_redirects is False
        assert client._client._trust_env is False
        with pytest.raises(PracticeAPIError) as error:
            client.verify_configured_account()

    assert len(requests) == 1
    assert "api-fxtrade.oanda.com" not in str(error.value)
    assert secret_sentinel not in str(error.value)
    assert FAKE_TOKEN not in repr(client)


def test_only_practice_mode_and_configured_credentials_can_create_client() -> None:
    missing_credentials = Settings(_env_file=None, execution_mode="practice")
    with pytest.raises(ValueError, match="credentials"):
        PracticeReadOnlyClient(missing_credentials)

    simulation_settings = Settings(
        _env_file=None,
        execution_mode="simulation",
        oanda_practice_token=FAKE_TOKEN,
        oanda_practice_account_id=FAKE_ACCOUNT_ID,
    )
    with pytest.raises(ValueError, match="practice execution mode"):
        PracticeReadOnlyClient(simulation_settings)

    with pytest.raises(ValidationError):
        AccountReference(id="account/../live")


def test_account_mismatch_fails_without_exposing_account_identifiers() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"accounts": [{"id": "111-222-3333333-445"}]},
        )

    with make_client(handler) as client, pytest.raises(PracticeAPIError) as error:
        client.verify_configured_account()

    assert str(error.value) == "Configured Practice account was not authorized"
    assert FAKE_ACCOUNT_ID not in str(error.value)
    assert FAKE_TOKEN not in repr(client)


def test_get_retries_are_bounded_and_never_retry_mutations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts: list[httpx.Request] = []
    sleeps: list[float] = []
    monkeypatch.setattr(oanda_read_only, "REST_REQUESTS_PER_SECOND", 1000)

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(request)
        if len(attempts) < 3:
            return httpx.Response(429, headers={"Retry-After": "0.1"})
        return httpx.Response(200, json=load_fixture("accounts.json"))

    with make_client(handler, sleeper=sleeps.append) as client:
        assert client.verify_configured_account().id == FAKE_ACCOUNT_ID

    assert len(attempts) == 3
    assert all(request.method == "GET" for request in attempts)
    assert [delay for delay in sleeps if delay > 0.01] == [0.1, 0.1]
    assert not hasattr(client, "submit_practice_order")


def test_client_respects_five_requests_per_second() -> None:
    requests: list[httpx.Request] = []
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=load_fixture("accounts.json"))

    with make_client(handler, sleeper=sleeps.append) as client:
        client.verify_configured_account()
        client.verify_configured_account()

    assert len(requests) == 2
    assert sleeps == [pytest.approx(1 / 5)]


@pytest.mark.parametrize("count", [0, -1, MAX_CANDLE_COUNT + 1])
def test_candle_count_is_bounded_before_any_request(count: int) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=load_fixture("candles.json"))

    with make_client(handler) as client, pytest.raises(ValueError, match="Candle count"):
        client.fetch_candles("EUR_USD", "M15", count=count)

    assert requests == []


def test_unsupported_instrument_and_granularity_fail_before_any_request() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=load_fixture("candles.json"))

    with make_client(handler) as client:
        with pytest.raises(ValueError, match="Instrument"):
            client.fetch_candles("GBP_USD", "M15")  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="Granularity"):
            client.fetch_candles("EUR_USD", "M5")  # type: ignore[arg-type]

    assert requests == []


def test_candle_parser_normalizes_utc_and_builds_stable_content_hash() -> None:
    payload = load_fixture("candles.json")
    batch = parse_candle_batch(
        payload,
        instrument="EUR_USD",
        granularity="M15",
        source="synthetic_fixture",
    )
    second_batch = parse_candle_batch(
        payload,
        instrument="EUR_USD",
        granularity="M15",
        source="synthetic_fixture",
    )

    assert batch.dataset_hash == second_batch.dataset_hash
    assert batch.candles[0].time.isoformat() == "2026-01-05T00:00:00+00:00"
    assert batch.candles[0].complete is True
    assert batch.candles[1].complete is False
    assert batch.alignment_timezone == "UTC"


def test_candle_parser_rejects_wrong_series_duplicate_times_and_invalid_ohlc() -> None:
    payload = load_fixture("candles.json")
    with pytest.raises(MarketDataError, match="requested series"):
        parse_candle_batch(
            payload,
            instrument="AUD_USD",
            granularity="M15",
            source="synthetic_fixture",
        )

    duplicate = load_fixture("candles.json")
    duplicate["candles"][1]["time"] = duplicate["candles"][0]["time"]
    with pytest.raises(MarketDataError, match="strictly increasing"):
        parse_candle_batch(
            duplicate,
            instrument="EUR_USD",
            granularity="M15",
            source="synthetic_fixture",
        )

    malformed = load_fixture("candles.json")
    malformed["candles"][0]["mid"]["h"] = "1.00000"
    with pytest.raises(MarketDataError, match="invalid data"):
        parse_candle_batch(
            malformed,
            instrument="EUR_USD",
            granularity="M15",
            source="synthetic_fixture",
        )


def test_ingest_persists_decimal_bars_and_deduplicated_manifest() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    batch = parse_candle_batch(
        load_fixture("candles.json"),
        instrument="EUR_USD",
        granularity="M15",
        source="synthetic_fixture",
    )
    with Session(engine) as session:
        assert persist_candle_batch(session, batch) == 2
        assert persist_candle_batch(session, batch) == 2
        candles = session.scalars(select(MarketCandleRecord)).all()
        manifests = session.scalars(select(DatasetManifestRecord)).all()

    assert len(candles) == 2
    assert len(manifests) == 1
    assert candles[0].mid_close == Decimal("1.10060")
    assert candles[1].complete is False
    assert manifests[0].source == "synthetic_fixture"
    assert manifests[0].dataset_hash == batch.dataset_hash
