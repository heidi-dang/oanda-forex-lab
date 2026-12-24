"""Approval-gated, fixed-host OANDA Practice order transport with no retries."""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any
from urllib.parse import quote

import httpx
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
    field_validator,
)

from backend.brokers.oanda_schemas import BrokerTransaction
from backend.core.config import (
    OANDA_PRACTICE_REST_ORIGIN,
    Settings,
    validate_practice_origin,
)
from backend.market_data.schemas import InstrumentName


class PracticeOrderError(RuntimeError):
    """Sanitized, non-retryable broker order error."""


class PracticeSubmissionUncertain(PracticeOrderError):
    """The remote side effect may have occurred; do not automatically retry."""


class PracticeOrderRejected(PracticeOrderError):
    """The broker returned a definite non-success response."""

    def __init__(self, status_code: int, error_code: str | None = None) -> None:
        self.status_code = status_code
        self.error_code = error_code
        super().__init__(f"Practice order rejected (HTTP {status_code})")


class MarketOrderInstruction(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    instrument: InstrumentName
    signed_units: Decimal = Field(max_digits=12, decimal_places=8, allow_inf_nan=False)
    stop_loss_price: Decimal = Field(
        gt=Decimal("0"),
        max_digits=18,
        decimal_places=10,
        allow_inf_nan=False,
    )
    client_extension_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,32}$")
    client_tag: str = Field(default="forex-lab", pattern=r"^[A-Za-z0-9_-]{1,64}$")
    price_bound: Decimal | None = Field(
        default=None,
        gt=Decimal("0"),
        max_digits=18,
        decimal_places=10,
        allow_inf_nan=False,
    )

    @field_validator("signed_units")
    @classmethod
    def reject_zero_units(cls, value: Decimal) -> Decimal:
        if value == Decimal("0"):
            raise ValueError("Market order units cannot be zero")
        return value

    def as_oanda_payload(self) -> dict[str, object]:
        order: dict[str, object] = {
            "type": "MARKET",
            "instrument": self.instrument,
            "units": format(self.signed_units, "f"),
            "timeInForce": "FOK",
            "positionFill": "OPEN_ONLY",
            "stopLossOnFill": {
                "price": format(self.stop_loss_price, "f"),
                "timeInForce": "GTC",
            },
            "clientExtensions": {
                "id": self.client_extension_id,
                "tag": self.client_tag,
            },
            "tradeClientExtensions": {
                "id": self.client_extension_id,
                "tag": self.client_tag,
            },
        }
        if self.price_bound is not None:
            order["priceBound"] = format(self.price_bound, "f")
        return {"order": order}


class PracticeOrderResponse(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    order_create_transaction: BrokerTransaction | None = Field(
        default=None,
        validation_alias="orderCreateTransaction",
    )
    order_fill_transaction: BrokerTransaction | None = Field(
        default=None,
        validation_alias="orderFillTransaction",
    )
    order_cancel_transaction: BrokerTransaction | None = Field(
        default=None,
        validation_alias="orderCancelTransaction",
    )
    order_reject_transaction: BrokerTransaction | None = Field(
        default=None,
        validation_alias="orderRejectTransaction",
    )
    order_reissue_transaction: BrokerTransaction | None = Field(
        default=None,
        validation_alias="orderReissueTransaction",
    )
    order_reissue_reject_transaction: BrokerTransaction | None = Field(
        default=None,
        validation_alias="orderReissueRejectTransaction",
    )
    related_transaction_ids: tuple[str, ...] = Field(
        default=(),
        validation_alias="relatedTransactionIDs",
    )
    last_transaction_id: str = Field(validation_alias="lastTransactionID", min_length=1)

    @field_validator("last_transaction_id")
    @classmethod
    def validate_last_transaction_id(cls, value: str) -> str:
        if not re.fullmatch(r"\d{1,64}", value):
            raise ValueError("OANDA transaction cursors must be numeric")
        return value


class PracticeOrderClient:
    """POST-only Practice order transport; it accepts no caller-supplied host."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if settings.execution_mode != "practice":
            raise PracticeOrderError("Practice order transport requires Practice mode")
        if not settings.broker_order_submission_enabled:
            raise PracticeOrderError("Practice order submission is disabled")
        if not settings.practice_order_submission_approved:
            raise PracticeOrderError("Practice order submission lacks owner approval")
        if not settings.practice_account_is_dedicated:
            raise PracticeOrderError("Practice order submission requires a dedicated account")
        if not settings.practice_client_extensions_supported:
            raise PracticeOrderError("Practice order correlation is not verified")
        if not settings.owner_auth_configured or any(
            not isinstance(value, SecretStr)
            for value in (
                settings.session_secret,
                settings.owner_password_hash,
            )
        ):
            raise PracticeOrderError("Owner authentication is required for Practice orders")
        if not isinstance(
            settings.database_url, SecretStr
        ) or not settings.database_url.get_secret_value().startswith(
            ("postgres://", "postgresql://", "postgresql+psycopg://")
        ):
            raise PracticeOrderError("Practice order submission requires PostgreSQL")
        if not isinstance(settings.oanda_practice_token, SecretStr) or not isinstance(
            settings.oanda_practice_account_id,
            SecretStr,
        ):
            raise PracticeOrderError("Practice credentials are not configured")
        self._origin = validate_practice_origin(OANDA_PRACTICE_REST_ORIGIN)
        self._account_id = settings.oanda_practice_account_id.get_secret_value()
        if not re.fullmatch(r"\d+(?:-\d+){3}", self._account_id):
            raise PracticeOrderError("Practice account identifier is invalid")
        token = settings.oanda_practice_token.get_secret_value()
        self._client = httpx.Client(
            base_url=self._origin,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
            timeout=httpx.Timeout(connect=3.0, read=10.0, write=3.0, pool=3.0),
            verify=True,
            follow_redirects=False,
            trust_env=False,
            limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
            transport=transport,
        )

    def __repr__(self) -> str:
        return "PracticeOrderClient(mode='practice', order_submission=True)"

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> PracticeOrderClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def submit_market_order(self, instruction: MarketOrderInstruction) -> PracticeOrderResponse:
        account = quote(self._account_id, safe="")
        try:
            response = self._client.post(
                f"/v3/accounts/{account}/orders",
                json=instruction.as_oanda_payload(),
            )
        except httpx.RequestError:
            raise PracticeSubmissionUncertain("Practice order outcome is unknown") from None
        if response.status_code == 201:
            try:
                payload: Any = response.json()
                parsed = PracticeOrderResponse.model_validate(payload)
            except (ValueError, ValidationError, TypeError):
                raise PracticeSubmissionUncertain(
                    "Practice order response could not be reconciled"
                ) from None
            transactions = _response_transactions(parsed)
            if any(transaction.account_id != self._account_id for transaction in transactions):
                raise PracticeSubmissionUncertain(
                    "Practice order response account could not be verified"
                )
            if parsed.order_create_transaction is not None:
                extensions = parsed.order_create_transaction.client_extensions
                if extensions is None or extensions.id != instruction.client_extension_id:
                    raise PracticeSubmissionUncertain(
                        "Practice order response correlation could not be verified"
                    )
            if (
                parsed.order_create_transaction is None
                and parsed.order_reject_transaction is None
                and parsed.order_cancel_transaction is None
            ):
                raise PracticeSubmissionUncertain(
                    "Practice order response lacks a definitive transaction"
                )
            return parsed
        if 400 <= response.status_code < 500 and response.status_code != 429:
            error_code = _safe_error_code(response)
            raise PracticeOrderRejected(response.status_code, error_code)
        raise PracticeSubmissionUncertain(
            f"Practice order outcome is unknown (HTTP {response.status_code})"
        )


def _safe_error_code(response: httpx.Response) -> str | None:
    try:
        payload = response.json()
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    code = payload.get("errorCode")
    if isinstance(code, str) and re.fullmatch(r"[A-Z0-9_]{1,64}", code):
        return code
    transaction = payload.get("orderRejectTransaction")
    if isinstance(transaction, dict):
        reason = transaction.get("rejectReason")
        if isinstance(reason, str) and re.fullmatch(r"[A-Z0-9_]{1,64}", reason):
            return reason
    return None


def _response_transactions(
    response: PracticeOrderResponse,
) -> tuple[BrokerTransaction, ...]:
    return tuple(
        transaction
        for transaction in (
            response.order_create_transaction,
            response.order_fill_transaction,
            response.order_cancel_transaction,
            response.order_reject_transaction,
            response.order_reissue_transaction,
            response.order_reissue_reject_transaction,
        )
        if transaction is not None
    )
