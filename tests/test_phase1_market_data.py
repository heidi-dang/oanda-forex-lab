from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from email.utils import format_datetime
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
    MAX_CANDLE_HISTORY,
    AccountReference,
    OandaHttpLogRedactionFilter,
    PracticeAPIError,
    PracticeReadOnlyClient,
)
from backend.core.config import Settings
from backend.market_data.calendar import DEFAULT_MARKET_CALENDAR
from backend.market_data.ingest import MarketDataError, parse_candle_batch, persist_candle_batch
from backend.storage.models import (
    Base,
    DatasetCandleRecord,
    DatasetManifestRecord,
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
    monotonic: Callable[[], float] | None = None,
    utc_now: Callable[[], datetime] | None = None,
    candle_page_size: int = MAX_CANDLE_COUNT,
) -> PracticeReadOnlyClient:
    settings = Settings(
        _env_file=None,
        execution_mode="practice",
        oanda_practice_token=FAKE_TOKEN,
        oanda_practice_account_id=account_id,
    )
    monotonic_clock = monotonic or (lambda: 100.0)
    return PracticeReadOnlyClient(
        settings,
        transport=httpx.MockTransport(handler),
        sleeper=sleeper,
        monotonic=monotonic_clock,
        random_value=lambda: 0.0,
        utc_now=utc_now or (lambda: datetime(2026, 1, 5, tzinfo=UTC)),
        candle_page_size=candle_page_size,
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


def test_practice_pricing_reads_fixed_account_scope_and_home_conversions() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/v3/accounts":
            return httpx.Response(200, json=load_fixture("accounts.json"))
        assert request.url.path == f"/v3/accounts/{FAKE_ACCOUNT_ID}/pricing"
        return httpx.Response(
            200,
            json={
                "time": "2026-01-05T00:00:00.000000000Z",
                "prices": [
                    {
                        "instrument": "EUR_USD",
                        "time": "2026-01-05T00:00:00.000000000Z",
                        "bids": [{"price": "1.0999", "liquidity": 1000000}],
                        "asks": [{"price": "1.1001", "liquidity": 1000000}],
                        "closeoutBid": "1.0998",
                        "closeoutAsk": "1.1002",
                        "status": "tradeable",
                    }
                ],
                "homeConversions": [
                    {
                        "currency": "USD",
                        "accountGain": "1.5001",
                        "accountLoss": "1.4999",
                        "positionValue": "1.5000",
                    }
                ],
            },
        )

    with make_client(handler) as client:
        snapshot = client.get_pricing(("EUR_USD",))

    assert snapshot.prices[0].instrument == "EUR_USD"
    assert snapshot.prices[0].bids[0].price == Decimal("1.0999")
    assert snapshot.prices[0].asks[0].price == Decimal("1.1001")
    assert snapshot.prices[0].status == "tradeable"
    assert snapshot.home_conversions[0].account_loss == Decimal("1.4999")
    assert [request.method for request in requests] == ["GET", "GET"]
    assert all(request.url.scheme == "https" for request in requests)
    assert all(request.url.host == "api-fxpractice.oanda.com" for request in requests)
    assert requests[-1].url.params["instruments"] == "EUR_USD"
    assert all(FAKE_TOKEN not in str(request.url) for request in requests)


def test_practice_pricing_rejects_missing_or_duplicate_requested_prices() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v3/accounts":
            return httpx.Response(200, json=load_fixture("accounts.json"))
        return httpx.Response(
            200,
            json={
                "time": "2026-01-05T00:00:00Z",
                "prices": [],
                "homeConversions": [],
            },
        )

    with make_client(handler) as client, pytest.raises(PracticeAPIError, match="pricing response"):
        client.get_pricing(("EUR_USD",))

    duplicate_payload = {
        "time": "2026-01-05T00:00:00Z",
        "prices": [
            {
                "instrument": "EUR_USD",
                "time": "2026-01-05T00:00:00Z",
                "bids": [{"price": "1.09", "liquidity": 1}],
                "asks": [{"price": "1.10", "liquidity": 1}],
                "status": "tradeable",
            },
            {
                "instrument": "EUR_USD",
                "time": "2026-01-05T00:00:00Z",
                "bids": [{"price": "1.09", "liquidity": 1}],
                "asks": [{"price": "1.10", "liquidity": 1}],
                "status": "tradeable",
            },
        ],
        "homeConversions": [],
    }

    def duplicate_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v3/accounts":
            return httpx.Response(200, json=load_fixture("accounts.json"))
        return httpx.Response(200, json=duplicate_payload)

    with (
        make_client(duplicate_handler) as client,
        pytest.raises(PracticeAPIError, match="pricing response"),
    ):
        client.get_pricing(("EUR_USD",))


def test_instrument_listing_ignores_metadata_outside_research_universe() -> None:
    instrument_payload = load_fixture("instruments.json")
    instrument_payload["instruments"].append({"name": "XAU_JPY", "pipLocation": 1})
    fixtures = {
        "/v3/accounts": load_fixture("accounts.json"),
        f"/v3/accounts/{FAKE_ACCOUNT_ID}/instruments": instrument_payload,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=fixtures[request.url.path])

    with make_client(handler) as client:
        instruments = client.get_instruments()

    assert [item.name for item in instruments] == ["EUR_USD", "AUD_USD", "USD_JPY"]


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
    assert [delay for delay in sleeps if delay > 0.01] == pytest.approx([0.1, 0.1])
    assert not hasattr(client, "submit_practice_order")


def test_retry_after_http_date_is_honored_and_shared_across_clients() -> None:
    wall_time = datetime(2026, 1, 5, tzinfo=UTC)
    monotonic_time = [100.0]
    sleeps: list[float] = []
    attempts = 0

    def sleeper(delay: float) -> None:
        sleeps.append(delay)
        monotonic_time[0] += delay

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(
                429,
                headers={
                    "Retry-After": format_datetime(
                        wall_time + timedelta(seconds=3),
                        usegmt=True,
                    )
                },
            )
        return httpx.Response(200, json=load_fixture("accounts.json"))

    def clock() -> float:
        return monotonic_time[0]

    with make_client(
        handler,
        sleeper=sleeper,
        monotonic=clock,
        utc_now=lambda: wall_time,
    ) as client:
        assert client.verify_configured_account().id == FAKE_ACCOUNT_ID

    assert attempts == 2
    assert sleeps == [3.0]


@pytest.mark.parametrize("retry_after", ("30", "NaN", "Infinity", "-1"))
def test_retry_after_beyond_deadline_fails_closed_without_sleeping(
    retry_after: str,
) -> None:
    attempts = 0
    sleeps: list[float] = []

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(429, headers={"Retry-After": retry_after})

    with (
        make_client(handler, sleeper=sleeps.append) as client,
        pytest.raises(
            PracticeAPIError,
            match="request budget",
        ),
    ):
        client.verify_configured_account()

    assert attempts == 1
    assert sleeps == []


def test_account_request_budget_is_shared_by_clients_with_the_same_clock() -> None:
    monotonic_time = [100.0]
    sleeps: list[float] = []

    def sleeper(delay: float) -> None:
        sleeps.append(delay)
        monotonic_time[0] += delay

    def clock() -> float:
        return monotonic_time[0]

    with (
        make_client(
            lambda _: httpx.Response(200, json=load_fixture("accounts.json")),
            sleeper=sleeper,
            monotonic=clock,
        ) as first,
        make_client(
            lambda _: httpx.Response(200, json=load_fixture("accounts.json")),
            sleeper=sleeper,
            monotonic=clock,
        ) as second,
    ):
        first.verify_configured_account()
        second.verify_configured_account()

    assert sleeps == [pytest.approx(0.2)]


def test_httpx_log_filter_redacts_account_paths_and_bearer_values() -> None:
    record = logging.LogRecord(
        "httpx",
        logging.INFO,
        __file__,
        1,
        "GET https://api-fxpractice.oanda.com/v3/accounts/%s Authorization: Bearer %s",
        (FAKE_ACCOUNT_ID, FAKE_TOKEN),
        None,
    )

    assert OandaHttpLogRedactionFilter().filter(record)
    rendered = record.getMessage()
    assert FAKE_ACCOUNT_ID not in rendered
    assert FAKE_TOKEN not in rendered
    assert "<redacted>" in rendered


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


@pytest.mark.parametrize("count", [0, -1, MAX_CANDLE_HISTORY + 1])
def test_candle_count_is_bounded_before_any_request(count: int) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=load_fixture("candles.json"))

    with make_client(handler) as client, pytest.raises(ValueError, match="Candle count"):
        client.fetch_candles("EUR_USD", "M15", count=count)

    assert requests == []


def test_candle_history_pages_backward_with_an_exclusive_time_boundary() -> None:
    requests: list[httpx.Request] = []
    source = load_fixture("candles.json")
    third = dict(source["candles"][0])
    third["time"] = "2026-01-05T00:30:00.000000000Z"
    third["complete"] = True

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        payload = load_fixture("candles.json")
        if "to" in request.url.params:
            payload["candles"] = [payload["candles"][0]]
        else:
            payload["candles"] = [payload["candles"][1], third]
        return httpx.Response(200, json=payload)

    with make_client(handler, candle_page_size=2) as client:
        batch = client.fetch_candles("EUR_USD", "M15", count=3)

    assert len(requests) == 2
    assert requests[0].url.params["count"] == "2"
    assert requests[1].url.params["count"] == "1"
    assert requests[1].url.params["to"] == "2026-01-05T00:14:59Z"
    assert [candle.time.isoformat() for candle in batch.candles] == [
        "2026-01-05T00:00:00+00:00",
        "2026-01-05T00:15:00+00:00",
        "2026-01-05T00:30:00+00:00",
    ]


def test_candle_history_rejects_a_nonadvancing_page() -> None:
    requests = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        payload = load_fixture("candles.json")
        payload["candles"] = payload["candles"][:1]
        return httpx.Response(200, json=payload)

    with (
        make_client(handler, candle_page_size=1) as client,
        pytest.raises(PracticeAPIError, match="did not advance"),
    ):
        client.fetch_candles("EUR_USD", "M15", count=2)

    assert requests == 2


def test_candle_history_stops_at_the_fixed_page_budget() -> None:
    request_count = 0
    start = datetime(2026, 1, 5, tzinfo=UTC)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        payload = load_fixture("candles.json")
        candle = dict(payload["candles"][0])
        candle["time"] = (
            (start - timedelta(minutes=15 * request_count))
            .isoformat(timespec="seconds")
            .replace("+00:00", "Z")
        )
        payload["candles"] = [candle]
        request_count += 1
        return httpx.Response(200, json=payload)

    with (
        make_client(handler, candle_page_size=1) as client,
        pytest.raises(PracticeAPIError, match="page limit"),
    ):
        client.fetch_candles("EUR_USD", "M15", count=21)

    assert request_count == 20


@pytest.mark.parametrize(
    ("previous", "current"),
    [
        (
            datetime(2024, 12, 24, 21, tzinfo=UTC),
            datetime(2024, 12, 25, 22, tzinfo=UTC),
        ),
        (
            datetime(2024, 12, 31, 21, tzinfo=UTC),
            datetime(2025, 1, 1, 22, tzinfo=UTC),
        ),
        (
            datetime(2025, 12, 24, 21, tzinfo=UTC),
            datetime(2025, 12, 25, 22, tzinfo=UTC),
        ),
        (
            datetime(2025, 12, 31, 21, tzinfo=UTC),
            datetime(2026, 1, 1, 22, tzinfo=UTC),
        ),
    ],
)
def test_oanda_holiday_hours_classify_the_observed_h1_gaps(
    previous: datetime,
    current: datetime,
) -> None:
    assert DEFAULT_MARKET_CALENDAR.is_scheduled_closure_gap(previous, current, "H1")

    unrelated_gap_start = datetime(2025, 1, 2, 8, tzinfo=UTC)
    unrelated_gap_end = datetime(2025, 1, 2, 11, tzinfo=UTC)
    assert not DEFAULT_MARKET_CALENDAR.is_scheduled_closure_gap(
        unrelated_gap_start,
        unrelated_gap_end,
        "H1",
    )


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
    assert batch.price_components == "MBA"
    assert batch.calendar_version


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

    unaligned = load_fixture("candles.json")
    unaligned["candles"][0]["time"] = "2026-01-05T00:01:00Z"
    with pytest.raises(MarketDataError, match="invalid data"):
        parse_candle_batch(
            unaligned,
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
        candles = session.scalars(select(DatasetCandleRecord)).all()
        manifests = session.scalars(select(DatasetManifestRecord)).all()

    assert len(candles) == 2
    assert len(manifests) == 1
    assert candles[0].mid_close == Decimal("1.10060")
    assert candles[1].complete is False
    assert manifests[0].source == "synthetic_fixture"
    assert manifests[0].dataset_hash == batch.dataset_hash
    assert manifests[0].quality_status == "partial"
    quality_flags = json.loads(manifests[0].quality_flags_json)
    assert quality_flags["incomplete_candle_count"] == 1
    assert quality_flags["unplanned_gap_count"] == 0
    assert json.loads(manifests[0].calendar_definition_json)["version"] == batch.calendar_version


def test_partial_components_are_labeled_and_mixed_components_are_rejected() -> None:
    payload = load_fixture("candles.json")
    for candle in payload["candles"]:
        candle["bid"] = None
    partial = parse_candle_batch(
        payload,
        instrument="EUR_USD",
        granularity="M15",
        source="synthetic_fixture",
    )
    assert partial.price_components == "MA"

    mixed_payload = load_fixture("candles.json")
    mixed_payload["candles"][0]["bid"] = None
    with pytest.raises(MarketDataError, match="invalid data"):
        parse_candle_batch(
            mixed_payload,
            instrument="EUR_USD",
            granularity="M15",
            source="synthetic_fixture",
        )


def test_corrected_candle_creates_a_new_immutable_dataset_version() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    payload = load_fixture("candles.json")
    original = parse_candle_batch(
        payload,
        instrument="EUR_USD",
        granularity="M15",
        source="synthetic_fixture",
    )
    corrected_payload = load_fixture("candles.json")
    corrected_payload["candles"][0]["mid"]["c"] = "1.10025"
    corrected = parse_candle_batch(
        corrected_payload,
        instrument="EUR_USD",
        granularity="M15",
        source="synthetic_fixture",
    )

    with Session(engine) as session:
        persist_candle_batch(session, original)
        persist_candle_batch(session, corrected)
        persist_candle_batch(session, original)
        rows = session.scalars(select(DatasetCandleRecord)).all()
        manifests = session.scalars(select(DatasetManifestRecord)).all()

    assert original.dataset_hash != corrected.dataset_hash
    assert len(rows) == 4
    assert {row.dataset_hash for row in rows} == {
        original.dataset_hash,
        corrected.dataset_hash,
    }
    original_first = min(
        (row for row in rows if row.dataset_hash == original.dataset_hash),
        key=lambda row: row.candle_time,
    )
    assert original_first.mid_close == Decimal("1.10060")
    assert len(manifests) == 2
