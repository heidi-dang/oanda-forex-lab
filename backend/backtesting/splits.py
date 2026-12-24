"""Deterministic chronological evaluation windows with warmup and embargo bars."""

from __future__ import annotations

from decimal import Decimal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from backend.market_data.schemas import CandleBatch
from backend.strategies.baselines import TIMEFRAME_DURATION


class EvaluationWindow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    start_index: int = Field(ge=0)
    end_index: int = Field(gt=0)
    evaluation_start_index: int = Field(ge=0)
    start_time: AwareDatetime
    end_time: AwareDatetime
    embargo_bars: int = Field(ge=0)

    @model_validator(mode="after")
    def validate_range(self) -> EvaluationWindow:
        if not self.start_index <= self.evaluation_start_index < self.end_index:
            raise ValueError("Evaluation window indices must be ordered and nonempty")
        return self

    @property
    def evaluation_bar_count(self) -> int:
        return self.end_index - self.evaluation_start_index


class ChronologicalSplits(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    dataset_hash: str
    total_bars: int
    train: EvaluationWindow
    validation: EvaluationWindow
    holdout: EvaluationWindow


class WalkForwardWindow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    training_end_index: int = Field(gt=0)
    evaluation_start_index: int = Field(gt=0)
    evaluation_end_index: int = Field(gt=0)
    evaluation_start_time: AwareDatetime
    evaluation_end_time: AwareDatetime
    embargo_bars: int = Field(ge=0)


def build_chronological_splits(
    batch: CandleBatch,
    *,
    train_fraction: Decimal = Decimal("0.60"),
    validation_fraction: Decimal = Decimal("0.20"),
    embargo_bars: int = 1,
    minimum_evaluation_bars: int = 10,
) -> ChronologicalSplits:
    """Create non-overlapping 60/20/20-style ranges; prior bars are warmup only."""
    if not ZERO < train_fraction < ONE:
        raise ValueError("Training fraction must be between zero and one")
    if not ZERO < validation_fraction < ONE:
        raise ValueError("Validation fraction must be between zero and one")
    if train_fraction + validation_fraction >= ONE:
        raise ValueError("Training and validation fractions must leave a holdout")
    if embargo_bars < 0 or minimum_evaluation_bars < 1:
        raise ValueError("Embargo and minimum evaluation bars are invalid")
    count = len(batch.candles)
    train_end = int(Decimal(count) * train_fraction)
    validation_end = int(Decimal(count) * (train_fraction + validation_fraction))
    bounds = (
        ("train", 0, 0, train_end, 0),
        (
            "validation",
            train_end,
            min(train_end + embargo_bars, validation_end),
            validation_end,
            min(embargo_bars, max(validation_end - train_end - 1, 0)),
        ),
        (
            "holdout",
            validation_end,
            min(validation_end + embargo_bars, count),
            count,
            min(embargo_bars, max(count - validation_end - 1, 0)),
        ),
    )
    windows: list[EvaluationWindow] = []
    duration = TIMEFRAME_DURATION[batch.granularity]
    for name, start_index, evaluation_start, end_index, actual_embargo in bounds:
        if end_index - evaluation_start < minimum_evaluation_bars:
            raise ValueError(f"{name} split has too few evaluation bars")
        start_time = batch.candles[evaluation_start].time
        end_time = (
            batch.candles[end_index].time
            if end_index < count
            else batch.candles[-1].time + duration
        )
        windows.append(
            EvaluationWindow(
                name=name,
                start_index=start_index,
                evaluation_start_index=evaluation_start,
                end_index=end_index,
                start_time=start_time,
                end_time=end_time,
                embargo_bars=actual_embargo,
            )
        )
    return ChronologicalSplits(
        dataset_hash=batch.dataset_hash,
        total_bars=count,
        train=windows[0],
        validation=windows[1],
        holdout=windows[2],
    )


def build_walk_forward_windows(
    batch: CandleBatch,
    *,
    initial_training_fraction: Decimal = Decimal("0.60"),
    window_count: int = 3,
    embargo_bars: int = 1,
    minimum_evaluation_bars: int = 10,
) -> tuple[WalkForwardWindow, ...]:
    """Create expanding-training, non-overlapping evaluation windows."""
    if not ZERO < initial_training_fraction < ONE:
        raise ValueError("Initial training fraction must be between zero and one")
    if window_count < 2 or embargo_bars < 0 or minimum_evaluation_bars < 1:
        raise ValueError("Walk-forward window settings are invalid")
    count = len(batch.candles)
    first_evaluation = int(Decimal(count) * initial_training_fraction)
    if first_evaluation >= count:
        raise ValueError("Initial training window leaves no evaluation bars")
    remaining = count - first_evaluation
    if remaining // window_count < minimum_evaluation_bars + embargo_bars:
        raise ValueError("Dataset is too short for the requested walk-forward windows")

    duration = TIMEFRAME_DURATION[batch.granularity]
    windows: list[WalkForwardWindow] = []
    prior_end = first_evaluation
    for index in range(window_count):
        raw_end = first_evaluation + (remaining * (index + 1)) // window_count
        evaluation_start = min(prior_end + embargo_bars, raw_end - 1)
        if raw_end - evaluation_start < minimum_evaluation_bars:
            raise ValueError("Walk-forward evaluation window has too few bars")
        end_time = (
            batch.candles[raw_end].time if raw_end < count else batch.candles[-1].time + duration
        )
        windows.append(
            WalkForwardWindow(
                name=f"walk_forward_{index + 1}",
                training_end_index=prior_end,
                evaluation_start_index=evaluation_start,
                evaluation_end_index=raw_end,
                evaluation_start_time=batch.candles[evaluation_start].time,
                evaluation_end_time=end_time,
                embargo_bars=evaluation_start - prior_end,
            )
        )
        prior_end = raw_end
    return tuple(windows)


ZERO = Decimal("0")
ONE = Decimal("1")
