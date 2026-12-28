"""Pure strategy baselines and explicitly seeded trailing-only indicators."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from typing import Literal, Protocol

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.domain.signals import PortfolioView, Signal
from backend.market_data.schemas import Candle, CandleHistory

ONE = Decimal("1")
TWO = Decimal("2")
ZERO = Decimal("0")
TIMEFRAME_DURATION = {"M15": timedelta(minutes=15), "H1": timedelta(hours=1)}


class Strategy(Protocol):
    strategy_id: str
    strategy_version: str

    @property
    def parameter_hash(self) -> str: ...

    @property
    def history_lookback(self) -> int: ...

    def on_bar(
        self,
        batch: CandleHistory,
        portfolio: PortfolioView,
        *,
        as_of: datetime,
    ) -> Signal | StrategyNoEntry | None: ...


class StrategyNoEntry(BaseModel):
    """An attempted entry that the strategy refuses for a specific reason."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    reason_codes: tuple[str, ...] = Field(min_length=1)


class _FrozenParameterizedStrategy[P: BaseModel]:
    _params: P
    _parameter_hash: str

    def _initialize_parameters(self, params: P) -> None:
        self._params = params
        self._parameter_hash = _parameter_hash(params)

    @property
    def params(self) -> P:
        return self._params

    @property
    def parameter_hash(self) -> str:
        return self._parameter_hash

    def _assert_parameter_hash(self) -> None:
        if _parameter_hash(self._params) != self._parameter_hash:
            raise RuntimeError("Strategy parameters changed after initialization")


class NoTradeStrategy:
    strategy_id = "NO_TRADE"
    strategy_version = "1.0.0"
    parameter_hash = sha256(b"{}").hexdigest()
    history_lookback = 1

    def on_bar(
        self,
        batch: CandleHistory,
        portfolio: PortfolioView,
        *,
        as_of: datetime,
    ) -> Signal | StrategyNoEntry | None:
        return None


class EmaCrossParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    fast_period: int = Field(default=20, ge=2, le=100)
    slow_period: int = Field(default=50, ge=3, le=250)
    atr_period: int = Field(default=14, ge=2, le=100)
    stop_multiple: Decimal = Field(default=Decimal("2"), gt=0, le=5)

    @model_validator(mode="after")
    def fast_must_precede_slow(self) -> EmaCrossParams:
        if self.fast_period >= self.slow_period:
            raise ValueError("Fast EMA period must be smaller than slow EMA period")
        return self


class RsiRevertParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    period: int = Field(default=14, ge=2, le=100)
    lower_threshold: Decimal = Field(default=Decimal("30"), ge=1, lt=50)
    upper_threshold: Decimal = Field(default=Decimal("70"), gt=50, le=99)
    trend_fast_period: int = Field(default=20, ge=2, le=100)
    trend_slow_period: int = Field(default=50, ge=3, le=250)
    atr_period: int = Field(default=14, ge=2, le=100)
    max_trend_atr_multiple: Decimal = Field(default=Decimal("0.5"), gt=0, le=5)
    stop_multiple: Decimal = Field(default=Decimal("1.5"), gt=0, le=5)
    maximum_holding_bars: int = Field(default=96, ge=1, le=10000)

    @model_validator(mode="after")
    def validate_thresholds_and_trend_periods(self) -> RsiRevertParams:
        if self.lower_threshold >= self.upper_threshold:
            raise ValueError("RSI lower threshold must be below upper threshold")
        if self.trend_fast_period >= self.trend_slow_period:
            raise ValueError("Fast trend EMA period must be smaller than slow period")
        return self


class DonchianParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    channel_period: int = Field(default=20, ge=2, le=250)
    atr_period: int = Field(default=14, ge=2, le=100)
    stop_multiple: Decimal = Field(default=Decimal("2"), gt=0, le=5)
    maximum_holding_bars: int = Field(default=96, ge=1, le=10000)


class RegimeFilterParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    trend_fast_period: int = Field(default=20, ge=2, le=100)
    trend_slow_period: int = Field(default=50, ge=3, le=250)
    atr_period: int = Field(default=14, ge=2, le=100)
    max_trend_atr_multiple: Decimal = Field(default=Decimal("1"), gt=0, le=10)
    allowed_regimes: tuple[Literal["RANGE", "TRENDING"], ...] = ("RANGE",)

    @model_validator(mode="after")
    def validate_filter_bounds(self) -> RegimeFilterParams:
        if self.trend_fast_period >= self.trend_slow_period:
            raise ValueError("Fast regime EMA period must be smaller than slow period")
        if not self.allowed_regimes or len(set(self.allowed_regimes)) != len(self.allowed_regimes):
            raise ValueError("Allowed regimes must be nonempty and unique")
        return self


class RegimeAssessment(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    as_of: AwareDatetime
    classification: Literal["RANGE", "TRENDING", "UNKNOWN"]
    entry_allowed: bool
    reason_codes: tuple[str, ...]
    trend_distance_atr: Decimal | None

    @field_validator("as_of")
    @classmethod
    def normalize_as_of(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)


class RegimeFilter:
    """Trailing-only classification; it can block entries but cannot size trades."""

    def __init__(self, params: RegimeFilterParams | None = None) -> None:
        self.params = params or RegimeFilterParams()

    def assess(self, batch: CandleHistory, *, as_of: datetime) -> RegimeAssessment:
        cutoff = _require_aware(as_of)
        candles = _eligible_candles(batch, cutoff)
        closes = _mid_closes(candles)
        fast = exponential_moving_average(closes, self.params.trend_fast_period)
        slow = exponential_moving_average(closes, self.params.trend_slow_period)
        atr = _atr(candles, self.params.atr_period)
        if not closes or fast[-1] is None or slow[-1] is None or atr is None or atr <= ZERO:
            return RegimeAssessment(
                as_of=cutoff,
                classification="UNKNOWN",
                entry_allowed=False,
                reason_codes=("REGIME_WARMUP_OR_INVALID",),
                trend_distance_atr=None,
            )
        trend_distance = abs(fast[-1] - slow[-1]) / atr
        classification: Literal["RANGE", "TRENDING"] = (
            "RANGE" if trend_distance <= self.params.max_trend_atr_multiple else "TRENDING"
        )
        allowed = classification in self.params.allowed_regimes
        return RegimeAssessment(
            as_of=cutoff,
            classification=classification,
            entry_allowed=allowed,
            reason_codes=((f"REGIME_{classification}",)),
            trend_distance_atr=trend_distance,
        )


class EmaCrossStrategy(_FrozenParameterizedStrategy[EmaCrossParams]):
    strategy_id = "EMA_CROSS"
    strategy_version = "1.0.0"

    def __init__(self, params: EmaCrossParams | None = None) -> None:
        self._initialize_parameters(params or EmaCrossParams())

    @property
    def history_lookback(self) -> int:
        return max(self.params.slow_period * 5 + 1, self.params.atr_period + 1)

    def on_bar(
        self,
        batch: CandleHistory,
        portfolio: PortfolioView,
        *,
        as_of: datetime,
    ) -> Signal | StrategyNoEntry | None:
        self._assert_parameter_hash()
        candles = _eligible_candles(batch, as_of)
        closes = _mid_closes(candles)
        fast = exponential_moving_average(closes, self.params.fast_period)
        slow = exponential_moving_average(closes, self.params.slow_period)
        if len(closes) < 2 or fast[-1] is None or fast[-2] is None:
            return None
        if slow[-1] is None or slow[-2] is None:
            return None
        crossed_up = fast[-2] <= slow[-2] and fast[-1] > slow[-1]
        crossed_down = fast[-2] >= slow[-2] and fast[-1] < slow[-1]
        return _cross_signal(
            batch,
            candles[-1],
            portfolio,
            as_of,
            crossed_up,
            crossed_down,
            _atr(candles, self.params.atr_period),
            self.params.stop_multiple,
            self.strategy_id,
            self.strategy_version,
            self.parameter_hash,
        )


class RsiRevertStrategy(_FrozenParameterizedStrategy[RsiRevertParams]):
    strategy_id = "RSI_REVERT"
    strategy_version = "1.0.0"

    def __init__(self, params: RsiRevertParams | None = None) -> None:
        self._initialize_parameters(params or RsiRevertParams())

    @property
    def history_lookback(self) -> int:
        return max(
            self.params.trend_slow_period * 5 + 1,
            self.params.period + 1,
            self.params.atr_period + 1,
        )

    def on_bar(
        self,
        batch: CandleHistory,
        portfolio: PortfolioView,
        *,
        as_of: datetime,
    ) -> Signal | StrategyNoEntry | None:
        self._assert_parameter_hash()
        candles = _eligible_candles(batch, as_of)
        if not candles:
            return None
        if (
            portfolio.position_units != ZERO
            and portfolio.bars_held >= self.params.maximum_holding_bars
        ):
            return _make_signal(
                batch,
                candles[-1],
                as_of,
                "FLAT",
                ("RSI_MAX_HOLD_EXIT",),
                None,
                self.strategy_id,
                self.strategy_version,
                self.parameter_hash,
            )
        closes = _mid_closes(candles)
        rsi = relative_strength_index(closes, self.params.period)
        atr = _atr(candles, self.params.atr_period)
        trend_fast = exponential_moving_average(closes, self.params.trend_fast_period)
        trend_slow = exponential_moving_average(closes, self.params.trend_slow_period)
        if len(closes) < 2 or rsi[-1] is None or rsi[-2] is None or atr is None:
            return None
        if trend_fast[-1] is None or trend_slow[-1] is None:
            return None
        current = rsi[-1]
        previous = rsi[-2]
        reasons: tuple[str, ...]
        if (portfolio.position_units > ZERO and previous < 50 <= current) or (
            portfolio.position_units < ZERO and previous > 50 >= current
        ):
            side = "FLAT"
            reasons = ("RSI_MEAN_REACHED",)
        else:
            if abs(trend_fast[-1] - trend_slow[-1]) > (atr * self.params.max_trend_atr_multiple):
                return None
            if (
                portfolio.position_units == ZERO
                and previous < self.params.lower_threshold <= current
            ):
                side = "LONG"
                reasons = ("RSI_RECOVERED_FROM_OVERSOLD", "RANGE_REGIME")
            elif (
                portfolio.position_units == ZERO
                and previous > self.params.upper_threshold >= current
            ):
                side = "SHORT"
                reasons = ("RSI_REVERTED_FROM_OVERBOUGHT", "RANGE_REGIME")
            else:
                return None
        if side != "FLAT" and atr <= ZERO:
            return StrategyNoEntry(reason_codes=("ATR_NOT_POSITIVE",))
        stop = atr * self.params.stop_multiple if side != "FLAT" else None
        return _make_signal(
            batch,
            candles[-1],
            as_of,
            side,
            reasons,
            stop,
            self.strategy_id,
            self.strategy_version,
            self.parameter_hash,
        )


class DonchianBreakoutStrategy(_FrozenParameterizedStrategy[DonchianParams]):
    strategy_id = "DONCHIAN"
    strategy_version = "1.0.0"

    def __init__(self, params: DonchianParams | None = None) -> None:
        self._initialize_parameters(params or DonchianParams())

    @property
    def history_lookback(self) -> int:
        return max(self.params.channel_period + 1, self.params.atr_period + 1)

    def on_bar(
        self,
        batch: CandleHistory,
        portfolio: PortfolioView,
        *,
        as_of: datetime,
    ) -> Signal | StrategyNoEntry | None:
        self._assert_parameter_hash()
        candles = _eligible_candles(batch, as_of)
        if not candles:
            return None
        if (
            portfolio.position_units != ZERO
            and portfolio.bars_held >= self.params.maximum_holding_bars
        ):
            return _make_signal(
                batch,
                candles[-1],
                as_of,
                "FLAT",
                ("DONCHIAN_MAX_HOLD_EXIT",),
                None,
                self.strategy_id,
                self.strategy_version,
                self.parameter_hash,
            )
        if len(candles) <= self.params.channel_period:
            return None
        prior = candles[-self.params.channel_period - 1 : -1]
        current = candles[-1]
        if any(item.mid is None for item in prior) or current.mid is None:
            return None
        prior_high = max(item.mid.high for item in prior if item.mid is not None)
        prior_low = min(item.mid.low for item in prior if item.mid is not None)
        close = current.mid.close
        if portfolio.position_units > ZERO and close < prior_low:
            side = "FLAT"
            reasons = ("DONCHIAN_LOWER_CHANNEL_EXIT",)
        elif portfolio.position_units < ZERO and close > prior_high:
            side = "FLAT"
            reasons = ("DONCHIAN_UPPER_CHANNEL_EXIT",)
        elif portfolio.position_units == ZERO and close > prior_high:
            side = "LONG"
            reasons = ("DONCHIAN_UPPER_BREAKOUT",)
        elif portfolio.position_units == ZERO and close < prior_low:
            side = "SHORT"
            reasons = ("DONCHIAN_LOWER_BREAKOUT",)
        else:
            return None
        atr = _atr(candles, self.params.atr_period)
        if side == "FLAT":
            stop = None
        elif atr is None or atr <= ZERO:
            return StrategyNoEntry(reason_codes=("ATR_NOT_POSITIVE",))
        else:
            stop = atr * self.params.stop_multiple
        return _make_signal(
            batch,
            current,
            as_of,
            side,
            reasons,
            stop,
            self.strategy_id,
            self.strategy_version,
            self.parameter_hash,
        )


def exponential_moving_average(
    values: Sequence[Decimal], period: int
) -> tuple[Decimal | None, ...]:
    if period < 2:
        raise ValueError("EMA period must be at least 2")
    output: list[Decimal | None] = [None] * len(values)
    if len(values) < period:
        return tuple(output)
    current = sum(values[:period], ZERO) / Decimal(period)
    output[period - 1] = current
    alpha = TWO / Decimal(period + 1)
    for index in range(period, len(values)):
        current = values[index] * alpha + current * (ONE - alpha)
        output[index] = current
    return tuple(output)


def relative_strength_index(values: Sequence[Decimal], period: int) -> tuple[Decimal | None, ...]:
    if period < 2:
        raise ValueError("RSI period must be at least 2")
    output: list[Decimal | None] = [None] * len(values)
    if len(values) <= period:
        return tuple(output)
    changes = [values[index] - values[index - 1] for index in range(1, len(values))]
    gains = [max(change, ZERO) for change in changes]
    losses = [max(-change, ZERO) for change in changes]
    average_gain = sum(gains[:period], ZERO) / Decimal(period)
    average_loss = sum(losses[:period], ZERO) / Decimal(period)
    output[period] = _rsi_value(average_gain, average_loss)
    for value_index in range(period + 1, len(values)):
        change_index = value_index - 1
        average_gain = (average_gain * Decimal(period - 1) + gains[change_index]) / Decimal(period)
        average_loss = (average_loss * Decimal(period - 1) + losses[change_index]) / Decimal(period)
        output[value_index] = _rsi_value(average_gain, average_loss)
    return tuple(output)


def _rsi_value(average_gain: Decimal, average_loss: Decimal) -> Decimal:
    if average_gain == ZERO and average_loss == ZERO:
        return Decimal("50")
    if average_loss == ZERO:
        return Decimal("100")
    if average_gain == ZERO:
        return ZERO
    relative_strength = average_gain / average_loss
    return Decimal("100") - Decimal("100") / (ONE + relative_strength)


def _eligible_candles(batch: CandleHistory, as_of: datetime) -> tuple[Candle, ...]:
    cutoff = _require_aware(as_of)
    duration = TIMEFRAME_DURATION[batch.granularity]
    trailing: list[Candle] = []
    for candle in batch.candles:
        if not candle.complete or candle.time + duration > cutoff:
            continue
        if candle.mid is None:
            trailing = []
            continue
        if (
            trailing
            and candle.time - trailing[-1].time != duration
            and not batch.market_calendar.is_scheduled_closure_gap(
                trailing[-1].time,
                candle.time,
                batch.granularity,
            )
        ):
            trailing = []
        trailing.append(candle)
    return tuple(trailing)


def _mid_closes(candles: Sequence[Candle]) -> tuple[Decimal, ...]:
    if any(candle.mid is None for candle in candles):
        return ()
    return tuple(candle.mid.close for candle in candles if candle.mid is not None)


def _atr(candles: Sequence[Candle], period: int) -> Decimal | None:
    if period < 1 or len(candles) <= period:
        return None
    if any(candle.mid is None for candle in candles[-period - 1 :]):
        return None
    ranges: list[Decimal] = []
    for index in range(len(candles) - period, len(candles)):
        previous = candles[index - 1].mid
        current = candles[index].mid
        if previous is None or current is None:
            return None
        ranges.append(
            max(
                current.high - current.low,
                abs(current.high - previous.close),
                abs(current.low - previous.close),
            )
        )
    return sum(ranges, ZERO) / Decimal(period)


def _cross_signal(
    batch: CandleHistory,
    candle: Candle,
    portfolio: PortfolioView,
    as_of: datetime,
    crossed_up: bool,
    crossed_down: bool,
    atr: Decimal | None,
    stop_multiple: Decimal,
    strategy_id: str,
    strategy_version: str,
    parameter_hash: str,
) -> Signal | StrategyNoEntry | None:
    if portfolio.position_units > ZERO and crossed_down:
        side = "FLAT"
        reasons = ("EMA_CROSS_DOWN_EXIT",)
    elif portfolio.position_units < ZERO and crossed_up:
        side = "FLAT"
        reasons = ("EMA_CROSS_UP_EXIT",)
    elif portfolio.position_units == ZERO and crossed_up:
        side = "LONG"
        reasons = ("EMA_CROSS_UP",)
    elif portfolio.position_units == ZERO and crossed_down:
        side = "SHORT"
        reasons = ("EMA_CROSS_DOWN",)
    else:
        return None
    if side != "FLAT" and (atr is None or atr <= ZERO):
        return StrategyNoEntry(reason_codes=("ATR_NOT_POSITIVE",))
    stop = atr * stop_multiple if side != "FLAT" and atr is not None else None
    return _make_signal(
        batch,
        candle,
        as_of,
        side,
        reasons,
        stop,
        strategy_id,
        strategy_version,
        parameter_hash,
    )


def _make_signal(
    batch: CandleHistory,
    candle: Candle,
    as_of: datetime,
    side: str,
    reasons: tuple[str, ...],
    stop_distance: Decimal | None,
    strategy_id: str,
    strategy_version: str,
    parameter_hash: str,
) -> Signal | None:
    cutoff = _require_aware(as_of)
    if not candle.complete or candle.mid is None:
        return None
    bar_end = candle.time + TIMEFRAME_DURATION[batch.granularity]
    if bar_end > cutoff:
        return None
    return Signal(
        strategy_id=strategy_id,
        strategy_version=strategy_version,
        parameter_hash=parameter_hash,
        instrument=batch.instrument,
        bar_end_utc=bar_end,
        side=side,
        reason_codes=reasons,
        stop_distance=stop_distance,
    )


def _parameter_hash(params: BaseModel) -> str:
    canonical = json.dumps(params.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return sha256(canonical.encode("utf-8")).hexdigest()


def _require_aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Strategy clock timestamps must be timezone-aware")
    return value.astimezone(UTC)
