"""Bounded, account-scoped Practice history without raw broker payloads."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal, cast

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from backend.api.auth import get_settings
from backend.api.execution import _service, require_owner
from backend.api.pagination import decode_page_cursor, encode_page_cursor
from backend.brokers.oanda_practice_orders import PracticeOrderError
from backend.brokers.oanda_schemas import BrokerTransaction
from backend.core.config import Settings
from backend.storage.database import get_db_session
from backend.storage.models import (
    PracticeBrokerTransaction,
    PracticeOrderIntent,
    PracticeReconciliationRecord,
    PracticeTradeProjection,
)

router = APIRouter(prefix="/api/v1/engine", tags=["engine"])


def _camel_case(name: str) -> str:
    first, *rest = name.split("_")
    return first + "".join(piece.title() for piece in rest)


class PageModel(BaseModel):
    model_config = ConfigDict(alias_generator=_camel_case, populate_by_name=True)

    mode: Literal["practice"]
    source: Literal["practice"]
    as_of: datetime
    next_cursor: str | None


class OrderItem(BaseModel):
    model_config = PageModel.model_config

    id: str
    instrument: str
    strategy_id: str
    signed_units: str
    stop_loss_price: str
    state: str
    created_at: datetime
    updated_at: datetime


class OrderPage(PageModel):
    items: list[OrderItem]


class FillItem(BaseModel):
    model_config = PageModel.model_config

    id: str
    order_id: str | None
    trade_id: str | None
    instrument: str | None
    signed_units: str | None
    price: str | None
    realized_pl: str | None
    commission: str | None
    financing: str | None
    observed_at: datetime | None


class FillPage(PageModel):
    items: list[FillItem]


class TradeItem(BaseModel):
    model_config = PageModel.model_config

    id: str
    intent_id: str | None
    instrument: str
    signed_units: str
    entry_price: str
    state: str
    updated_at: datetime


class TradePage(PageModel):
    items: list[TradeItem]


class PositionItem(BaseModel):
    model_config = PageModel.model_config

    id: str
    instrument: str
    signed_units: str
    entry_price: str
    observed_at: datetime


class PositionPage(PageModel):
    items: list[PositionItem]


class RiskDecisionItem(BaseModel):
    model_config = PageModel.model_config

    id: str
    decision: str
    risk_snapshot_id: str | None
    decision_hash: str | None
    error_code: str | None
    observed_at: datetime


class RiskDecisionPage(PageModel):
    items: list[RiskDecisionItem]


class ReconciliationItem(BaseModel):
    model_config = PageModel.model_config

    id: str
    status: Literal["clean", "drift", "failed"]
    last_transaction_id: str
    snapshot_hash: str
    discrepancy_codes: list[str]
    created_at: datetime


class ReconciliationPage(PageModel):
    items: list[ReconciliationItem]


def _account_scope(request: Request, settings: Settings) -> str:
    if settings.execution_mode != "practice":
        raise HTTPException(
            status_code=503,
            detail="Practice history is unavailable in simulation mode",
        )
    try:
        return _service(request).account_scope_hash
    except PracticeOrderError:
        raise HTTPException(status_code=503, detail="Practice history is unavailable") from None


def _page_meta(next_cursor: str | None) -> dict[str, object]:
    return {
        "mode": "practice",
        "source": "practice",
        "as_of": datetime.now(UTC),
        "next_cursor": next_cursor,
    }


def _decimal(value: Decimal | None) -> str | None:
    return format(value, "f") if value is not None else None


@router.get("/orders", response_model=OrderPage, dependencies=[Depends(require_owner)])
def list_orders(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    db: Annotated[Session, Depends(get_db_session)],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
    state: Annotated[str | None, Query(min_length=1, max_length=24)] = None,
) -> OrderPage:
    account_hash = _account_scope(request, settings)
    filters = {"state": state}
    position = decode_page_cursor(
        cursor,
        settings=settings,
        scope=account_hash,
        resource="practice-orders",
        filters=filters,
    )
    statement = select(PracticeOrderIntent).where(
        PracticeOrderIntent.execution_mode == "practice",
        PracticeOrderIntent.account_hash == account_hash,
    )
    if state:
        statement = statement.where(PracticeOrderIntent.state == state)
    if position:
        statement = statement.where(
            or_(
                PracticeOrderIntent.created_at < position.timestamp,
                and_(
                    PracticeOrderIntent.created_at == position.timestamp,
                    PracticeOrderIntent.id < position.item_id,
                ),
            )
        )
    rows = db.scalars(
        statement.order_by(
            PracticeOrderIntent.created_at.desc(),
            PracticeOrderIntent.id.desc(),
        )
        .limit(limit + 1)
    ).all()
    next_cursor = None
    if len(rows) > limit:
        row = rows[limit - 1]
        next_cursor = encode_page_cursor(
            settings=settings,
            scope=account_hash,
            resource="practice-orders",
            filters=filters,
            timestamp=row.created_at,
            item_id=row.id,
        )
    return OrderPage(
        **_page_meta(next_cursor),
        items=[
            OrderItem(
                id=row.id,
                instrument=row.instrument,
                strategy_id=row.strategy_id,
                signed_units=format(row.signed_units, "f"),
                stop_loss_price=format(row.stop_loss_price, "f"),
                state=row.state,
                created_at=row.created_at,
                updated_at=row.updated_at,
            )
            for row in rows[:limit]
        ],
    )


@router.get("/fills", response_model=FillPage, dependencies=[Depends(require_owner)])
def list_fills(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    db: Annotated[Session, Depends(get_db_session)],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
) -> FillPage:
    account_hash = _account_scope(request, settings)
    position = decode_page_cursor(
        cursor,
        settings=settings,
        scope=account_hash,
        resource="practice-fills",
        filters={},
    )
    statement = select(PracticeBrokerTransaction).where(
        PracticeBrokerTransaction.execution_mode == "practice",
        PracticeBrokerTransaction.account_hash == account_hash,
        PracticeBrokerTransaction.transaction_type == "ORDER_FILL",
    )
    if position:
        statement = statement.where(
            or_(
                PracticeBrokerTransaction.received_at < position.timestamp,
                and_(
                    PracticeBrokerTransaction.received_at == position.timestamp,
                    PracticeBrokerTransaction.id < position.item_id,
                ),
            )
        )
    rows = db.scalars(
        statement.order_by(
            PracticeBrokerTransaction.received_at.desc(),
            PracticeBrokerTransaction.id.desc(),
        ).limit(limit + 1)
    ).all()
    items: list[FillItem] = []
    for row in rows[:limit]:
        try:
            transaction = BrokerTransaction.model_validate_json(row.event_json)
        except ValidationError:
            raise HTTPException(
                status_code=503,
                detail="Practice fill history is unavailable",
            ) from None
        items.append(
            FillItem(
                id=row.transaction_id,
                order_id=transaction.order_id,
                trade_id=transaction.trade_id,
                instrument=transaction.instrument,
                signed_units=_decimal(transaction.units),
                price=_decimal(transaction.price),
                realized_pl=_decimal(transaction.realized_pl),
                commission=_decimal(transaction.commission),
                financing=_decimal(transaction.financing),
                observed_at=transaction.time,
            )
        )
    next_cursor = None
    if len(rows) > limit:
        row = rows[limit - 1]
        next_cursor = encode_page_cursor(
            settings=settings,
            scope=account_hash,
            resource="practice-fills",
            filters={},
            timestamp=row.received_at,
            item_id=row.id,
        )
    return FillPage(
        **_page_meta(next_cursor),
        items=items,
    )


@router.get("/trades", response_model=TradePage, dependencies=[Depends(require_owner)])
def list_trades(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    db: Annotated[Session, Depends(get_db_session)],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
    state: Annotated[str | None, Query(min_length=1, max_length=16)] = None,
) -> TradePage:
    account_hash = _account_scope(request, settings)
    filters = {"state": state}
    position = decode_page_cursor(
        cursor,
        settings=settings,
        scope=account_hash,
        resource="practice-trades",
        filters=filters,
    )
    statement = select(PracticeTradeProjection).where(
        PracticeTradeProjection.execution_mode == "practice",
        PracticeTradeProjection.account_hash == account_hash,
    )
    if state:
        statement = statement.where(PracticeTradeProjection.state == state)
    if position:
        statement = statement.where(
            or_(
                PracticeTradeProjection.updated_at < position.timestamp,
                and_(
                    PracticeTradeProjection.updated_at == position.timestamp,
                    PracticeTradeProjection.id < position.item_id,
                ),
            )
        )
    rows = db.scalars(
        statement.order_by(
            PracticeTradeProjection.updated_at.desc(),
            PracticeTradeProjection.id.desc(),
        )
        .limit(limit + 1)
    ).all()
    next_cursor = None
    if len(rows) > limit:
        row = rows[limit - 1]
        next_cursor = encode_page_cursor(
            settings=settings,
            scope=account_hash,
            resource="practice-trades",
            filters=filters,
            timestamp=row.updated_at,
            item_id=row.id,
        )
    return TradePage(
        **_page_meta(next_cursor),
        items=[
            TradeItem(
                id=row.broker_trade_id,
                intent_id=row.intent_id,
                instrument=row.instrument,
                signed_units=format(row.signed_units, "f"),
                entry_price=format(row.entry_price, "f"),
                state=row.state,
                updated_at=row.updated_at,
            )
            for row in rows[:limit]
        ],
    )


@router.get("/positions", response_model=PositionPage, dependencies=[Depends(require_owner)])
def list_positions(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    db: Annotated[Session, Depends(get_db_session)],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
) -> PositionPage:
    account_hash = _account_scope(request, settings)
    position = decode_page_cursor(
        cursor,
        settings=settings,
        scope=account_hash,
        resource="practice-positions",
        filters={},
    )
    statement = select(PracticeTradeProjection).where(
        PracticeTradeProjection.execution_mode == "practice",
        PracticeTradeProjection.account_hash == account_hash,
        PracticeTradeProjection.state == "open",
    )
    if position:
        statement = statement.where(
            or_(
                PracticeTradeProjection.updated_at < position.timestamp,
                and_(
                    PracticeTradeProjection.updated_at == position.timestamp,
                    PracticeTradeProjection.id < position.item_id,
                ),
            )
        )
    rows = db.scalars(
        statement.order_by(
            PracticeTradeProjection.updated_at.desc(),
            PracticeTradeProjection.id.desc(),
        ).limit(limit + 1)
    ).all()
    next_cursor = None
    if len(rows) > limit:
        row = rows[limit - 1]
        next_cursor = encode_page_cursor(
            settings=settings,
            scope=account_hash,
            resource="practice-positions",
            filters={},
            timestamp=row.updated_at,
            item_id=row.id,
        )
    return PositionPage(
        **_page_meta(next_cursor),
        items=[
            PositionItem(
                id=row.broker_trade_id,
                instrument=row.instrument,
                signed_units=format(row.signed_units, "f"),
                entry_price=format(row.entry_price, "f"),
                observed_at=row.updated_at,
            )
            for row in rows[:limit]
        ],
    )


@router.get("/decisions", response_model=RiskDecisionPage, dependencies=[Depends(require_owner)])
def list_risk_decisions(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    db: Annotated[Session, Depends(get_db_session)],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
) -> RiskDecisionPage:
    account_hash = _account_scope(request, settings)
    position = decode_page_cursor(
        cursor,
        settings=settings,
        scope=account_hash,
        resource="practice-decisions",
        filters={},
    )
    statement = select(PracticeOrderIntent).where(
        PracticeOrderIntent.execution_mode == "practice",
        PracticeOrderIntent.account_hash == account_hash,
    )
    if position:
        statement = statement.where(
            or_(
                PracticeOrderIntent.created_at < position.timestamp,
                and_(
                    PracticeOrderIntent.created_at == position.timestamp,
                    PracticeOrderIntent.id < position.item_id,
                ),
            )
        )
    rows = db.scalars(
        statement.order_by(
            PracticeOrderIntent.created_at.desc(),
            PracticeOrderIntent.id.desc(),
        ).limit(limit + 1)
    ).all()
    next_cursor = None
    if len(rows) > limit:
        row = rows[limit - 1]
        next_cursor = encode_page_cursor(
            settings=settings,
            scope=account_hash,
            resource="practice-decisions",
            filters={},
            timestamp=row.created_at,
            item_id=row.id,
        )
    return RiskDecisionPage(
        **_page_meta(next_cursor),
        items=[
            RiskDecisionItem(
                id=row.id,
                decision=row.state,
                risk_snapshot_id=row.risk_snapshot_id,
                decision_hash=row.risk_decision_hash,
                error_code=row.error_code,
                observed_at=row.created_at,
            )
            for row in rows[:limit]
        ],
    )


@router.get(
    "/reconciliations",
    response_model=ReconciliationPage,
    dependencies=[Depends(require_owner)],
)
def list_reconciliations(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    db: Annotated[Session, Depends(get_db_session)],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
) -> ReconciliationPage:
    account_hash = _account_scope(request, settings)
    position = decode_page_cursor(
        cursor,
        settings=settings,
        scope=account_hash,
        resource="practice-reconciliations",
        filters={},
    )
    statement = select(PracticeReconciliationRecord).where(
        PracticeReconciliationRecord.execution_mode == "practice",
        PracticeReconciliationRecord.account_hash == account_hash,
    )
    if position:
        statement = statement.where(
            or_(
                PracticeReconciliationRecord.created_at < position.timestamp,
                and_(
                    PracticeReconciliationRecord.created_at == position.timestamp,
                    PracticeReconciliationRecord.id < position.item_id,
                ),
            )
        )
    rows = db.scalars(
        statement.order_by(
            PracticeReconciliationRecord.created_at.desc(),
            PracticeReconciliationRecord.id.desc(),
        ).limit(limit + 1)
    ).all()
    items: list[ReconciliationItem] = []
    for row in rows[:limit]:
        try:
            discrepancies = json.loads(row.discrepancy_codes_json)
        except (TypeError, json.JSONDecodeError):
            raise HTTPException(
                status_code=503,
                detail="Practice reconciliation history is unavailable",
            ) from None
        if not isinstance(discrepancies, list) or any(
            not isinstance(code, str) for code in discrepancies
        ):
            raise HTTPException(
                status_code=503,
                detail="Practice reconciliation history is unavailable",
            )
        items.append(
            ReconciliationItem(
                id=row.id,
                status=cast(Literal["clean", "drift", "failed"], row.status),
                last_transaction_id=row.last_transaction_id,
                snapshot_hash=row.snapshot_hash,
                discrepancy_codes=discrepancies,
                created_at=row.created_at,
            )
        )
    next_cursor = None
    if len(rows) > limit:
        row = rows[limit - 1]
        next_cursor = encode_page_cursor(
            settings=settings,
            scope=account_hash,
            resource="practice-reconciliations",
            filters={},
            timestamp=row.created_at,
            item_id=row.id,
        )
    return ReconciliationPage(
        **_page_meta(next_cursor),
        items=items,
    )
