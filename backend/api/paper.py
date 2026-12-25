"""Local-paper API contract; portfolio execution is enabled in the worker stage."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal, NoReturn

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, ConfigDict, Field

from backend.api.execution import (
    require_owner,
    require_owner_mutation,
    require_recent_owner_mutation,
)

router = APIRouter(prefix="/api/v1/paper", tags=["paper"])


def _camel_case(name: str) -> str:
    first, *rest = name.split("_")
    return first + "".join(piece.title() for piece in rest)


class PaperPortfolioCreate(BaseModel):
    model_config = ConfigDict(
        alias_generator=_camel_case,
        populate_by_name=True,
        extra="forbid",
        frozen=True,
    )

    name: str = Field(min_length=1, max_length=80)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    initial_balance: Decimal = Field(gt=0, allow_inf_nan=False)
    dataset_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    strategy_version_id: str = Field(min_length=1, max_length=80)
    risk_policy_version_id: str = Field(min_length=1, max_length=80)


class PaperPortfolio(BaseModel):
    model_config = ConfigDict(alias_generator=_camel_case, populate_by_name=True)

    portfolio_id: str
    name: str
    mode: Literal["simulation"]
    source: Literal["local_paper"]
    currency: str
    initial_balance: str
    state: Literal["paused", "running", "fault"]
    generation: int
    dataset_hash: str
    strategy_version_id: str
    risk_policy_version_id: str
    created_at: datetime
    updated_at: datetime


class PaperPortfolioPage(BaseModel):
    model_config = ConfigDict(alias_generator=_camel_case, populate_by_name=True)

    mode: Literal["simulation"]
    source: Literal["local_paper"]
    as_of: datetime
    items: list[PaperPortfolio]
    next_cursor: str | None


def _unavailable() -> NoReturn:
    raise HTTPException(status_code=503, detail="Local paper worker is unavailable")


@router.post(
    "/portfolios",
    status_code=201,
    response_model=PaperPortfolio,
    dependencies=[Depends(require_owner_mutation)],
)
def create_paper_portfolio(request: PaperPortfolioCreate) -> PaperPortfolio:
    del request
    _unavailable()


@router.get("/portfolios", response_model=PaperPortfolioPage, dependencies=[Depends(require_owner)])
def list_paper_portfolios(
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
) -> PaperPortfolioPage:
    del limit, cursor
    _unavailable()


@router.get(
    "/portfolios/{portfolio_id}",
    response_model=PaperPortfolio,
    dependencies=[Depends(require_owner)],
)
def get_paper_portfolio(
    portfolio_id: Annotated[str, Path(min_length=1, max_length=80)],
) -> PaperPortfolio:
    del portfolio_id
    _unavailable()


@router.post(
    "/portfolios/{portfolio_id}/start",
    response_model=PaperPortfolio,
    dependencies=[Depends(require_recent_owner_mutation)],
)
def start_paper_portfolio(
    portfolio_id: Annotated[str, Path(min_length=1, max_length=80)],
) -> PaperPortfolio:
    del portfolio_id
    _unavailable()


@router.post(
    "/portfolios/{portfolio_id}/pause",
    response_model=PaperPortfolio,
    dependencies=[Depends(require_owner_mutation)],
)
def pause_paper_portfolio(
    portfolio_id: Annotated[str, Path(min_length=1, max_length=80)],
) -> PaperPortfolio:
    del portfolio_id
    _unavailable()
