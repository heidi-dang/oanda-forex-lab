"""Fixed-host, GET-only OANDA v20 Practice client."""

from __future__ import annotations

import logging
import math
import random
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from email.utils import parsedate_to_datetime
from hashlib import sha256
from typing import Any, Literal, cast
from urllib.parse import quote

import httpx
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)

from backend.brokers.oanda_schemas import PracticeTransactionsPage
from backend.core.config import (
    OANDA_PRACTICE_REST_ORIGIN,
    Settings,
    validate_practice_origin,
)
from backend.domain.instruments import InstrumentSpec
from backend.market_data.calendar import DEFAULT_MARKET_CALENDAR, MarketCalendar
from backend.market_data.ingest import parse_candle_batch
from backend.market_data.schemas import Candle, CandleBatch, Granularity, InstrumentName

MAX_CANDLE_COUNT = 5000
MAX_CANDLE_HISTORY = 100000
MAX_CANDLE_PAGES = 20
REST_REQUESTS_PER_SECOND = 5
MAX_ATTEMPTS = 3
REQUEST_DEADLINE_SECONDS = 15.0
RESEARCH_INSTRUMENTS = frozenset({"EUR_USD", "AUD_USD", "USD_JPY"})
_ACCOUNT_PATH_RE = re.compile(r"(/v3/accounts/)\d+(?:-\d+){3}")
_BEARER_RE = re.compile(r"(?i)(bearer\s+)[^\s,'\"<>]+")


@dataclass
class _RequestBudget:
    clock: Callable[[], float]
    lock: threading.Lock = field(default_factory=threading.Lock)
    next_request_at: float = 0.0
    backoff_until: float = 0.0


_REQUEST_BUDGETS: dict[tuple[str, Callable[[], float]], _RequestBudget] = {}
_REQUEST_BUDGETS_LOCK = threading.Lock()


class OandaHttpLogRedactionFilter(logging.Filter):
    """Remove account path segments and bearer values from HTTPX log records."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        message = _ACCOUNT_PATH_RE.sub(r"\1<redacted>", message)
        message = _BEARER_RE.sub(r"\1<redacted>", message)
        record.msg = message
        record.args = ()
        return True


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _shared_request_budget(account_id: str, clock: Callable[[], float]) -> _RequestBudget:
    # The account ID itself is never retained in the process-wide budget registry.
    key = (sha256(account_id.encode("utf-8")).hexdigest(), clock)
    with _REQUEST_BUDGETS_LOCK:
        return _REQUEST_BUDGETS.setdefault(key, _RequestBudget(clock=clock))


class PracticeAPIError(RuntimeError):
    """Sanitized broker error with no response body, URL, or credential."""


class AccountReference(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    id: str

    @field_validator("id")
    @classmethod
    def validate_id(cls, value: str) -> str:
        if not re.fullmatch(r"\d+(?:-\d+){3}", value):
            raise ValueError("Unexpected account identifier format")
        return value


class AccountSnapshot(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    id: str
    currency: str = Field(min_length=3, max_length=3)
    balance: Decimal
    nav: Decimal = Field(validation_alias="NAV")
    margin_available: Decimal = Field(validation_alias="marginAvailable")
    last_transaction_id: str = Field(validation_alias="lastTransactionID")


class PricingLevel(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    price: Decimal = Field(gt=0, allow_inf_nan=False)
    liquidity: int = Field(ge=0)


class HomeConversion(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    currency: str = Field(min_length=3, max_length=3)
    account_gain: Decimal = Field(validation_alias="accountGain", gt=0, allow_inf_nan=False)
    account_loss: Decimal = Field(validation_alias="accountLoss", gt=0, allow_inf_nan=False)
    position_value: Decimal = Field(validation_alias="positionValue", gt=0, allow_inf_nan=False)


class PracticeInstrumentPrice(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    instrument: InstrumentName
    time: datetime
    bids: tuple[PricingLevel, ...] = Field(min_length=1)
    asks: tuple[PricingLevel, ...] = Field(min_length=1)
    status: str = Field(min_length=1, max_length=24)
    closeout_bid: Decimal | None = Field(
        default=None, validation_alias="closeoutBid", gt=0, allow_inf_nan=False
    )
    closeout_ask: Decimal | None = Field(
        default=None, validation_alias="closeoutAsk", gt=0, allow_inf_nan=False
    )

    @field_validator("time")
    @classmethod
    def normalize_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Practice pricing timestamps must include a timezone")
        return value.astimezone(UTC)


class PracticePricingSnapshot(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    prices: tuple[PracticeInstrumentPrice, ...] = Field(min_length=1)
    home_conversions: tuple[HomeConversion, ...] = Field(
        default=(), validation_alias="homeConversions"
    )
    time: datetime

    @field_validator("time")
    @classmethod
    def normalize_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Practice pricing snapshot timestamps must include a timezone")
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def reject_duplicate_items(self) -> PracticePricingSnapshot:
        if len({price.instrument for price in self.prices}) != len(self.prices):
            raise ValueError("Practice pricing snapshot contains duplicate instruments")
        if len({conversion.currency for conversion in self.home_conversions}) != len(
            self.home_conversions
        ):
            raise ValueError("Practice pricing snapshot contains duplicate conversions")
        return self


class ClientExtensionReference(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    id: str | None = Field(default=None, max_length=32)


class PracticeStopLossOrder(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    order_id: str = Field(validation_alias="id", min_length=1, max_length=64)
    state: Literal["PENDING", "TRIGGERED", "FILLED", "CANCELLED"]
    order_type: Literal["STOP_LOSS"] = Field(validation_alias="type")
    trade_id: str = Field(validation_alias="tradeID", min_length=1, max_length=64)
    price: Decimal = Field(gt=0, allow_inf_nan=False)


class PracticeOpenOrder(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    order_id: str = Field(validation_alias="id", min_length=1, max_length=64)
    state: str = Field(min_length=1, max_length=24)
    order_type: str = Field(validation_alias="type", min_length=1, max_length=32)
    instrument: InstrumentName
    units: Decimal | None = Field(default=None, allow_inf_nan=False)
    price: Decimal | None = Field(default=None, gt=0, allow_inf_nan=False)
    client_extensions: ClientExtensionReference | None = Field(
        default=None,
        validation_alias="clientExtensions",
    )
    trade_id: str | None = Field(default=None, validation_alias="tradeID", max_length=64)

    @model_validator(mode="after")
    def validate_order_units(self) -> PracticeOpenOrder:
        if self.order_type == "STOP_LOSS" and self.units is not None:
            raise ValueError("Stop-loss orders are linked to a trade, not sized by units")
        if self.order_type == "STOP_LOSS" and (self.trade_id is None or self.price is None):
            raise ValueError("Stop-loss orders require a linked trade and price")
        return self


class PracticeOpenTrade(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    trade_id: str = Field(validation_alias="id", min_length=1, max_length=64)
    state: str = Field(min_length=1, max_length=24)
    instrument: InstrumentName
    current_units: Decimal = Field(validation_alias="currentUnits", allow_inf_nan=False)
    price: Decimal = Field(gt=0, allow_inf_nan=False)
    stop_loss_order: PracticeStopLossOrder | None = Field(
        default=None,
        validation_alias="stopLossOrder",
    )

    @property
    def stop_loss_order_id(self) -> str | None:
        return self.stop_loss_order.order_id if self.stop_loss_order is not None else None


class PracticePositionSide(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    units: Decimal = Field(allow_inf_nan=False)


class PracticePosition(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    instrument: InstrumentName
    long: PracticePositionSide
    short: PracticePositionSide

    @model_validator(mode="after")
    def validate_directional_units(self) -> PracticePosition:
        if self.long.units < 0 or self.short.units > 0:
            raise ValueError("Position units do not match their long/short sides")
        return self


class PracticeAccountState(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    currency: str = Field(min_length=3, max_length=3)
    balance: Decimal = Field(allow_inf_nan=False)
    nav: Decimal = Field(validation_alias="NAV", allow_inf_nan=False)
    unrealized_pl: Decimal = Field(validation_alias="unrealizedPL", allow_inf_nan=False)
    realized_pl: Decimal = Field(validation_alias="pl", allow_inf_nan=False)
    financing: Decimal = Field(allow_inf_nan=False)
    commission: Decimal = Field(ge=0, allow_inf_nan=False)
    guaranteed_execution_fees: Decimal = Field(
        validation_alias="guaranteedExecutionFees",
        ge=0,
        allow_inf_nan=False,
    )
    margin_used: Decimal = Field(validation_alias="marginUsed", allow_inf_nan=False)
    margin_available: Decimal = Field(validation_alias="marginAvailable", allow_inf_nan=False)
    open_trade_count: int = Field(validation_alias="openTradeCount", ge=0)
    open_position_count: int = Field(validation_alias="openPositionCount", ge=0)
    pending_order_count: int = Field(validation_alias="pendingOrderCount", ge=0)
    last_transaction_id: str = Field(validation_alias="lastTransactionID")
    orders: tuple[PracticeOpenOrder, ...]
    trades: tuple[PracticeOpenTrade, ...]
    positions: tuple[PracticePosition, ...]

    @model_validator(mode="after")
    def validate_snapshot_counts(self) -> PracticeAccountState:
        open_trades = sum(trade.state == "OPEN" for trade in self.trades)
        open_positions = sum(
            position.long.units + position.short.units != 0 for position in self.positions
        )
        pending_orders = sum(order.state == "PENDING" for order in self.orders)
        if (
            open_trades != self.open_trade_count
            or open_positions != self.open_position_count
            or pending_orders != self.pending_order_count
        ):
            raise ValueError("Practice account summary counts do not match its required arrays")
        tolerance = Decimal("0.00000001")
        if abs(self.nav - (self.balance + self.unrealized_pl)) > tolerance:
            raise ValueError("Practice NAV does not reconcile to balance and unrealized P/L")
        if (
            self.margin_used < 0
            or abs(self.margin_available - (self.nav - self.margin_used)) > tolerance
        ):
            raise ValueError("Practice available margin does not reconcile to NAV and margin used")
        return self

    @field_validator("last_transaction_id")
    @classmethod
    def validate_transaction_cursor(cls, value: str) -> str:
        if not re.fullmatch(r"\d{1,64}", value):
            raise ValueError("OANDA transaction cursors must be numeric")
        return value


class PracticeReadOnlyClient:
    """GET-only adapter. It never accepts a host or exposes mutation methods."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
        sleeper: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        random_value: Callable[[], float] = random.random,
        utc_now: Callable[[], datetime] = _utc_now,
        candle_page_size: int = MAX_CANDLE_COUNT,
    ) -> None:
        if settings.execution_mode != "practice":
            raise ValueError("Practice read access requires practice execution mode")
        if not isinstance(settings.oanda_practice_account_id, SecretStr) or not isinstance(
            settings.oanda_practice_token,
            SecretStr,
        ):
            raise ValueError("Practice credentials are not configured")
        self._origin = validate_practice_origin(OANDA_PRACTICE_REST_ORIGIN)
        self._account_id = settings.oanda_practice_account_id.get_secret_value()
        self._configured_account = AccountReference(id=self._account_id)
        token = settings.oanda_practice_token.get_secret_value()
        self._client = httpx.Client(
            base_url=self._origin,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
            },
            timeout=httpx.Timeout(connect=3.0, read=10.0, write=3.0, pool=3.0),
            verify=True,
            follow_redirects=False,
            trust_env=False,
            limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
            transport=transport,
        )
        self._sleeper = sleeper
        self._monotonic = monotonic
        self._random_value: Callable[[], float] = random_value
        self._utc_now = utc_now
        if type(candle_page_size) is not int or not 1 <= candle_page_size <= MAX_CANDLE_COUNT:
            raise ValueError("Candle page size must be within the fixed broker request limit")
        self._candle_page_size = candle_page_size
        self._request_budget = _shared_request_budget(self._account_id, monotonic)
        for logger_name in ("httpx", "httpcore"):
            logger = logging.getLogger(logger_name)
            if not any(isinstance(item, OandaHttpLogRedactionFilter) for item in logger.filters):
                logger.addFilter(OandaHttpLogRedactionFilter())

    def __repr__(self) -> str:
        return "PracticeReadOnlyClient(mode='practice', order_submission=False)"

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> PracticeReadOnlyClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def verify_configured_account(self) -> AccountReference:
        accounts = self._get_json("/v3/accounts").get("accounts")
        if not isinstance(accounts, list):
            raise PracticeAPIError("Practice API response did not match expected schema")
        try:
            account_references = [AccountReference.model_validate(item) for item in accounts]
        except (ValidationError, TypeError):
            raise PracticeAPIError("Practice API response did not match expected schema") from None
        if self._configured_account not in account_references:
            raise PracticeAPIError("Configured Practice account was not authorized")
        return self._configured_account

    def get_account_snapshot(self) -> AccountSnapshot:
        self.verify_configured_account()
        account_id = quote(self._account_id, safe="")
        response = self._get_json(f"/v3/accounts/{account_id}")
        payload = response.get("account")
        if isinstance(payload, dict):
            payload = {
                **payload,
                "lastTransactionID": response.get("lastTransactionID"),
            }
        try:
            snapshot = AccountSnapshot.model_validate(payload)
        except (ValidationError, TypeError):
            raise PracticeAPIError("Practice API response did not match expected schema") from None
        if snapshot.id != self._account_id:
            raise PracticeAPIError("Practice API returned an unexpected account")
        return snapshot

    def get_pricing(
        self,
        instruments: tuple[InstrumentName, ...],
    ) -> PracticePricingSnapshot:
        """Fetch account-scoped prices and home-currency conversions over fixed-host GET."""
        if (
            not instruments
            or len(instruments) > len(RESEARCH_INSTRUMENTS)
            or len(instruments) != len(set(instruments))
            or any(instrument not in RESEARCH_INSTRUMENTS for instrument in instruments)
        ):
            raise ValueError(
                "Pricing requests must use unique instruments in the research universe"
            )
        self.verify_configured_account()
        account_id = quote(self._account_id, safe="")
        requested = set(instruments)
        payload = self._get_json(
            f"/v3/accounts/{account_id}/pricing",
            params={"instruments": ",".join(instruments)},
        )
        try:
            snapshot = PracticePricingSnapshot.model_validate(payload)
        except (ValidationError, TypeError, ValueError):
            raise PracticeAPIError(
                "Practice pricing response did not match expected schema"
            ) from None
        returned = {price.instrument for price in snapshot.prices}
        if returned != requested:
            raise PracticeAPIError("Practice pricing response did not match requested instruments")
        return snapshot

    def get_account_state(self) -> PracticeAccountState:
        """Fetch a sanitized read-only account projection for reconciliation."""
        self.verify_configured_account()
        account_id = quote(self._account_id, safe="")
        response = self._get_json(f"/v3/accounts/{account_id}")
        payload = response.get("account")
        if not isinstance(payload, dict) or payload.get("id") != self._account_id:
            raise PracticeAPIError("Practice API returned an unexpected account")
        sanitized_payload = {key: value for key, value in payload.items() if key != "id"}
        sanitized_payload["lastTransactionID"] = response.get("lastTransactionID")
        try:
            return PracticeAccountState.model_validate(sanitized_payload)
        except (ValidationError, TypeError):
            raise PracticeAPIError("Practice account state did not match expected schema") from None

    def get_transactions_since(self, transaction_id: str) -> PracticeTransactionsPage:
        if not re.fullmatch(r"\d{1,64}", transaction_id):
            raise ValueError("Unexpected transaction cursor format")
        account_id = quote(self._account_id, safe="")
        payload = self._get_json(
            f"/v3/accounts/{account_id}/transactions/sinceid",
            params={"id": transaction_id},
        )
        try:
            page = PracticeTransactionsPage.model_validate(payload)
        except (ValidationError, TypeError):
            raise PracticeAPIError(
                "Practice transaction response did not match expected schema"
            ) from None
        cursor_value = int(transaction_id)
        transaction_values = [int(transaction.transaction_id) for transaction in page.transactions]
        if (
            page.last_transaction_id
            and int(page.last_transaction_id) < cursor_value
            or any(value <= cursor_value for value in transaction_values)
            or transaction_values != sorted(set(transaction_values))
            or (transaction_values and transaction_values[-1] > int(page.last_transaction_id))
            or (not transaction_values and int(page.last_transaction_id) != cursor_value)
        ):
            raise PracticeAPIError("Practice transaction page is incomplete or out of order")
        if any(transaction.account_id != self._account_id for transaction in page.transactions):
            raise PracticeAPIError("Practice transaction account could not be verified")
        return page

    def get_instruments(self) -> tuple[InstrumentSpec, ...]:
        self.verify_configured_account()
        account_id = quote(self._account_id, safe="")
        payload = self._get_json(f"/v3/accounts/{account_id}/instruments").get("instruments")
        if not isinstance(payload, list):
            raise PracticeAPIError("Practice API response did not match expected schema")
        if any(not isinstance(item, dict) for item in payload):
            raise PracticeAPIError("Practice API response did not match expected schema")
        research_instruments = [
            item for item in payload if item.get("name") in RESEARCH_INSTRUMENTS
        ]
        if not research_instruments:
            raise PracticeAPIError("Practice account has no instruments in the research universe")
        try:
            return tuple(InstrumentSpec.model_validate(item) for item in research_instruments)
        except (ValidationError, TypeError):
            raise PracticeAPIError("Practice API response did not match expected schema") from None

    def fetch_candles(
        self,
        instrument: InstrumentName,
        granularity: Granularity,
        *,
        count: int = 500,
        calendar: MarketCalendar = DEFAULT_MARKET_CALENDAR,
    ) -> CandleBatch:
        if instrument not in RESEARCH_INSTRUMENTS:
            raise ValueError("Instrument is outside the initial research universe")
        if granularity not in {"M15", "H1"}:
            raise ValueError("Granularity is outside the initial research scope")
        if type(count) is not int:
            raise ValueError(f"Candle count must be between 1 and {MAX_CANDLE_HISTORY}")
        if not 1 <= count <= MAX_CANDLE_HISTORY:
            raise ValueError(f"Candle count must be between 1 and {MAX_CANDLE_HISTORY}")
        path_instrument = quote(instrument, safe="_")
        path = f"/v3/instruments/{path_instrument}/candles"
        candles: list[Candle] = []
        earlier_than: datetime | None = None
        for _ in range(MAX_CANDLE_PAGES):
            requested_count = min(count - len(candles), self._candle_page_size)
            params: dict[str, str | int] = {
                "granularity": granularity,
                "count": requested_count,
                "price": "MBA",
                "smooth": "false",
                "dailyAlignment": 0,
                "alignmentTimezone": "UTC",
                "weeklyAlignment": "Monday",
            }
            if earlier_than is not None:
                to_time = earlier_than - timedelta(seconds=1)
                params["to"] = to_time.isoformat(timespec="seconds").replace("+00:00", "Z")
            payload = self._get_json(path, params=params)
            raw_candles = payload.get("candles")
            if (
                payload.get("instrument") != instrument
                or payload.get("granularity") != granularity
                or not isinstance(raw_candles, list)
            ):
                raise PracticeAPIError("Practice candle response did not match expected schema")
            if not raw_candles:
                break
            if len(raw_candles) > requested_count:
                raise PracticeAPIError("Practice candle page exceeded its requested count")
            try:
                page = parse_candle_batch(
                    payload,
                    instrument=instrument,
                    granularity=granularity,
                    source="oanda_practice",
                    calendar=calendar,
                )
            except (ValidationError, TypeError, ValueError):
                raise PracticeAPIError(
                    "Practice candle response did not match expected schema"
                ) from None
            page_candles = page.candles
            if earlier_than is not None:
                page_candles = tuple(
                    candle for candle in page_candles if candle.time < earlier_than
                )
                if not page_candles:
                    raise PracticeAPIError("Practice candle pagination did not advance")
            if candles and page_candles[-1].time >= candles[0].time:
                raise PracticeAPIError("Practice candle pagination did not advance")
            candles[0:0] = page_candles
            if len(page.candles) < requested_count or len(candles) == count:
                break
            earlier_than = page_candles[0].time
        else:
            raise PracticeAPIError("Practice candle pagination exceeded its page limit")
        if not candles:
            raise PracticeAPIError("Practice API returned no candle data")
        return CandleBatch.build(
            instrument=instrument,
            granularity=granularity,
            source="oanda_practice",
            candles=tuple(candles),
            calendar=calendar,
        )

    def _wait_for_rate_slot(self, deadline: float) -> None:
        interval = 1.0 / REST_REQUESTS_PER_SECOND
        with self._request_budget.lock:
            now = self._monotonic()
            delay = max(
                0.0,
                self._request_budget.next_request_at - now,
                self._request_budget.backoff_until - now,
            )
            if now + delay >= deadline:
                raise PracticeAPIError("Practice API request budget was exhausted")
            if delay:
                self._sleeper(delay)
                now = self._monotonic()
            self._request_budget.next_request_at = now + interval

    def _retry_delay(self, attempt: int, response: httpx.Response | None) -> float:
        if response is not None:
            retry_after = response.headers.get("Retry-After")
            if retry_after is not None:
                try:
                    server_delay = float(retry_after)
                    if not math.isfinite(server_delay) or server_delay < 0:
                        return REQUEST_DEADLINE_SECONDS + 1
                    return server_delay
                except ValueError:
                    try:
                        retry_at = parsedate_to_datetime(retry_after)
                        if retry_at.tzinfo is None:
                            retry_at = retry_at.replace(tzinfo=UTC)
                        seconds = (retry_at - self._utc_now().astimezone(UTC)).total_seconds()
                        return max(seconds, 0.0)
                    except (TypeError, ValueError, OverflowError):
                        pass
        jitter = float(self._random_value())
        if not math.isfinite(jitter):
            jitter = 0.0
        jitter = min(max(jitter, 0.0), 1.0)
        delay = 0.25 * (2**attempt) + 0.1 * jitter
        return min(float(delay), 2.0)

    def _defer_account_requests(self, delay: float) -> None:
        with self._request_budget.lock:
            self._request_budget.backoff_until = max(
                self._request_budget.backoff_until,
                self._monotonic() + delay,
            )

    def _get_json(
        self,
        path: str,
        *,
        params: dict[str, str | int] | None = None,
    ) -> dict[str, Any]:
        if not path.startswith("/v3/") or path.startswith("//"):
            raise ValueError("Only fixed v20 relative paths are allowed")
        deadline = self._monotonic() + REQUEST_DEADLINE_SECONDS
        for attempt in range(MAX_ATTEMPTS):
            self._wait_for_rate_slot(deadline)
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                raise PracticeAPIError("Practice API request budget was exhausted")
            try:
                response = self._client.get(
                    path,
                    params=params,
                    timeout=min(10.0, remaining),
                )
            except httpx.RequestError:
                if attempt + 1 < MAX_ATTEMPTS:
                    delay = self._retry_delay(attempt, None)
                    self._defer_account_requests(delay)
                    if self._monotonic() + delay >= deadline:
                        raise PracticeAPIError(
                            "Practice API request budget was exhausted"
                        ) from None
                    continue
                raise PracticeAPIError("Practice API is unavailable") from None
            if response.status_code == 429 or response.status_code >= 500:
                delay = self._retry_delay(attempt, response)
                self._defer_account_requests(delay)
                if attempt + 1 < MAX_ATTEMPTS:
                    if self._monotonic() + delay >= deadline:
                        raise PracticeAPIError(
                            "Practice API request budget was exhausted"
                        ) from None
                    continue
                raise PracticeAPIError(
                    f"Practice API returned HTTP {response.status_code}"
                ) from None
            if response.status_code < 200 or response.status_code >= 300:
                raise PracticeAPIError(f"Practice API returned HTTP {response.status_code}")
            try:
                payload = response.json()
            except ValueError:
                raise PracticeAPIError("Practice API returned invalid JSON") from None
            if not isinstance(payload, dict):
                raise PracticeAPIError("Practice API response did not match expected schema")
            return cast(dict[str, Any], payload)
        raise PracticeAPIError("Practice API is unavailable")
