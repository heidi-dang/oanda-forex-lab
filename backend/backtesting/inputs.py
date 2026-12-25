"""Offline reconstruction of registered experiment inputs."""

from __future__ import annotations

import json
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.backtesting.experiments import ExperimentStateError, get_experiment
from backend.backtesting.runner import BacktestRequest
from backend.backtesting.service import _validate_experiment_inputs
from backend.domain.instruments import InstrumentSpec
from backend.market_data.ingest import load_candle_batch
from backend.market_data.schemas import CandleBatch
from backend.simulation.engine import SimulationCosts
from backend.storage.models import StrategyVersionRecord
from backend.strategies.baselines import (
    DonchianBreakoutStrategy,
    DonchianParams,
    EmaCrossParams,
    EmaCrossStrategy,
    NoTradeStrategy,
    RsiRevertParams,
    RsiRevertStrategy,
    Strategy,
)


@dataclass(frozen=True)
class ResearchInputs:
    batch: CandleBatch
    strategy: Strategy
    instrument: InstrumentSpec
    costs: SimulationCosts
    request: BacktestRequest


def load_registered_inputs(
    db: Session, *, owner_key: str, experiment_id: str
) -> ResearchInputs:
    experiment = get_experiment(db, experiment_id=experiment_id, owner_key=owner_key)
    record = db.scalars(
        select(StrategyVersionRecord).where(
            StrategyVersionRecord.owner_key == owner_key,
            StrategyVersionRecord.strategy_id == experiment.strategy_id,
            StrategyVersionRecord.semantic_version == experiment.strategy_version,
            StrategyVersionRecord.approved.is_(True),
        )
    ).one_or_none()
    if record is None:
        raise ExperimentStateError("Approved strategy version unavailable")
    strategy: Strategy
    match record.strategy_id:
        case "NO_TRADE":
            if json.loads(record.parameters_json) != {}:
                raise ExperimentStateError("Invalid no-trade parameters")
            strategy = NoTradeStrategy()
        case "EMA_CROSS":
            strategy = EmaCrossStrategy(EmaCrossParams.model_validate_json(record.parameters_json))
        case "RSI_REVERT":
            strategy = RsiRevertStrategy(
                RsiRevertParams.model_validate_json(record.parameters_json)
            )
        case "DONCHIAN":
            strategy = DonchianBreakoutStrategy(
                DonchianParams.model_validate_json(record.parameters_json)
            )
        case _:
            raise ExperimentStateError("Unsupported strategy version")
    configuration = json.loads(experiment.configuration_json)
    inputs = ResearchInputs(
        batch=load_candle_batch(db, experiment.dataset_hash),
        strategy=strategy,
        instrument=InstrumentSpec.model_validate(configuration["instrument_spec"]),
        costs=SimulationCosts.model_validate(configuration["simulation_costs"]),
        request=BacktestRequest.model_validate(configuration["backtest_request"]),
    )
    _validate_experiment_inputs(
        experiment,
        owner_key=owner_key,
        batch=inputs.batch,
        strategy=inputs.strategy,
        instrument_spec=inputs.instrument,
        costs=inputs.costs,
        request=inputs.request,
    )
    return inputs
