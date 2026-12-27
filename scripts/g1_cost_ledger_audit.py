"""Run a bounded, private-data cost-ledger diagnostic for G1.

This is not a strategy backtest or an acceptance gate. It uses a provisional
OANDA Australia standard commission assumption, one-tick slippage, and no
financing because its scripted round trips stay within one intraday window.
It performs only GET requests through PracticeReadOnlyClient and never submits
an order. Output intentionally omits balances, prices, rates, P&L, dates, and
dataset identifiers.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.backtesting.accounting import reconcile_simulation_accounting
from backend.brokers.oanda_read_only import PracticeReadOnlyClient
from backend.core.config import Settings
from backend.domain.instruments import InstrumentSpec
from backend.domain.signals import PortfolioView, Signal
from backend.market_data.calendar import MarketCalendar, MarketClosureInterval
from backend.market_data.schemas import Candle, CandleBatch, CandlePrice
from backend.risk.engine import RiskPolicy
from backend.simulation.engine import (
    ConversionObservation,
    SimulationConfig,
    SimulationCosts,
    run_simulation,
)
from backend.storage.database import create_database_engine
from backend.storage.models import DatasetCandleRecord, DatasetManifestRecord

ZERO = Decimal("0")
ONE = Decimal("1")
RESEARCH_INSTRUMENTS = ("AUD_USD", "EUR_USD", "USD_JPY")
H1 = timedelta(hours=1)
MAXIMUM_CONVERSION_AGE_SECONDS = 259200
# OANDA Australia Raw spreads + Commissions Price Sheet, February 2026:
# https://legal.oanda.com/?code=core_pricing_commissions_price_sheet&language=en
STANDARD_AU_COMMISSION_PER_100K = Decimal("3.50")
COMMISSION_PER_UNIT_AUD = STANDARD_AU_COMMISSION_PER_100K / Decimal("100000")


class _OneShotLedgerAudit:
    strategy_id = "G1_COST_LEDGER_AUDIT"
    strategy_version = "1.0.0"
    parameter_hash = "c" * 64
    history_lookback = 8

    def __init__(self, entry_at: datetime, instrument: str, tick: Decimal) -> None:
        self.entry_at = entry_at
        self.instrument = instrument
        self.tick = tick

    def on_bar(
        self,
        batch: CandleBatch,
        portfolio: PortfolioView,
        *,
        as_of: datetime,
    ) -> Signal | None:
        if portfolio.position_units and portfolio.bars_held >= 1:
            return Signal(
                strategy_id=self.strategy_id,
                strategy_version=self.strategy_version,
                parameter_hash=self.parameter_hash,
                instrument=self.instrument,  # type: ignore[arg-type]
                bar_end_utc=as_of,
                side="FLAT",
                reason_codes=("AUDIT_EXIT",),
            )
        if portfolio.position_units == ZERO and as_of == self.entry_at:
            return Signal(
                strategy_id=self.strategy_id,
                strategy_version=self.strategy_version,
                parameter_hash=self.parameter_hash,
                instrument=self.instrument,  # type: ignore[arg-type]
                bar_end_utc=as_of,
                side="LONG",
                reason_codes=("AUDIT_ENTRY",),
                stop_distance=self.tick * Decimal("50"),
            )
        return None


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _price(row: DatasetCandleRecord, component: str) -> CandlePrice | None:
    values = tuple(
        getattr(row, f"{component}_{suffix}") for suffix in ("open", "high", "low", "close")
    )
    if any(value is None for value in values):
        return None
    return CandlePrice(o=values[0], h=values[1], l=values[2], c=values[3])


def _load_private_batches(session: Session) -> dict[str, CandleBatch]:
    batches: dict[str, CandleBatch] = {}
    for instrument in RESEARCH_INSTRUMENTS:
        manifest = session.scalars(
            select(DatasetManifestRecord)
            .where(
                DatasetManifestRecord.source == "oanda_practice",
                DatasetManifestRecord.granularity == "H1",
                DatasetManifestRecord.instrument == instrument,
                DatasetManifestRecord.quality_status == "complete",
            )
            .order_by(DatasetManifestRecord.created_at.desc())
        ).first()
        if manifest is None:
            raise RuntimeError("validated_private_manifest_missing")

        rows = session.scalars(
            select(DatasetCandleRecord)
            .where(DatasetCandleRecord.dataset_hash == manifest.dataset_hash)
            .order_by(DatasetCandleRecord.candle_time)
        ).all()
        calendar_data = json.loads(manifest.calendar_definition_json)
        calendar = MarketCalendar(
            version=manifest.calendar_version,
            closures=tuple(
                MarketClosureInterval.model_validate(item)
                for item in calendar_data.get("closures", [])
            ),
        )
        candles = tuple(
            Candle(
                time=_utc(row.candle_time),
                bid=_price(row, "bid"),
                ask=_price(row, "ask"),
                mid=_price(row, "mid"),
                volume=row.volume,
                complete=row.complete,
            )
            for row in rows
        )
        batch = CandleBatch.build(
            instrument=instrument,  # type: ignore[arg-type]
            granularity="H1",
            source="oanda_practice",
            candles=candles,
            calendar=calendar,
        )
        if batch.dataset_hash != manifest.dataset_hash:
            raise RuntimeError("private_manifest_hash_reconstruction_failed")
        batches[instrument] = batch
    return batches


def _prior_mid(batch: CandleBatch, instant: datetime) -> tuple[Decimal, datetime]:
    candidates = [
        candle
        for candle in batch.candles
        if candle.time + H1 <= instant and candle.complete and candle.mid is not None
    ]
    if not candidates:
        raise RuntimeError("prior_conversion_observation_missing")
    candle = max(candidates, key=lambda item: item.time)
    effective_at = candle.time + H1
    if (instant - effective_at).total_seconds() > MAXIMUM_CONVERSION_AGE_SECONDS:
        raise RuntimeError("stale_conversion_observation")
    assert candle.mid is not None
    return candle.mid.close, effective_at


def _audit_window(batch: CandleBatch) -> tuple[Candle, ...]:
    for index in range(1, len(batch.candles) - 12):
        window = batch.candles[index : index + 12]
        if not all(
            candle.complete and candle.bid and candle.ask and candle.mid for candle in window
        ):
            continue
        if any(
            later.time - earlier.time != H1
            for earlier, later in zip(window, window[1:], strict=False)
        ):
            continue
        if any(candle.time.date() != window[0].time.date() for candle in window):
            continue
        # Stay well before the OANDA New York-day rollover; no finance charge is
        # claimed by this one-round-trip diagnostic.
        if window[-1].time.hour >= 17:
            continue
        return window
    raise RuntimeError("intraday_contiguous_window_missing")


def _conversion_observations(
    instrument: str,
    window: tuple[Candle, ...],
    batches: dict[str, CandleBatch],
) -> tuple[ConversionObservation, ...]:
    observations: dict[datetime, ConversionObservation] = {}
    for candle in window:
        aud_usd, aud_effective = _prior_mid(batches["AUD_USD"], candle.time)
        if instrument == "USD_JPY":
            usd_jpy, jpy_effective = _prior_mid(batches["USD_JPY"], candle.time)
            effective_at = max(aud_effective, jpy_effective)
            # JPY -> USD -> AUD, using only quotes published by this event time.
            rate = ONE / (usd_jpy * aud_usd)
        else:
            effective_at = aud_effective
            # USD -> AUD, using the prior completed AUD/USD bar.
            rate = ONE / aud_usd
        observations[effective_at] = ConversionObservation(
            effective_at=effective_at,
            published_at=effective_at,
            rate=rate,
            source_id="oanda_practice_prior_complete_h1_mid",
        )
    return tuple(observations[key] for key in sorted(observations))


def _audit_instrument(
    name: str,
    full_batch: CandleBatch,
    batches: dict[str, CandleBatch],
    spec: InstrumentSpec,
) -> dict[str, bool | str]:
    window = _audit_window(full_batch)
    batch = CandleBatch.build(
        instrument=name,  # type: ignore[arg-type]
        granularity="H1",
        source="oanda_practice",
        candles=window,
        calendar=full_batch.market_calendar,
    )
    tick = Decimal("1").scaleb(-spec.display_precision)
    max_observed_spread = max(c.ask.open - c.bid.open for c in window if c.ask and c.bid)
    costs = SimulationCosts(
        account_currency="AUD",
        conversion_observations=_conversion_observations(name, window, batches),
        maximum_conversion_age_seconds=MAXIMUM_CONVERSION_AGE_SECONDS,
        commission_per_unit=COMMISSION_PER_UNIT_AUD,
        slippage_price=tick,
        financing_per_unit_per_bar=ZERO,
        conversion_stress_factor=Decimal("2"),
        assumption_label=(
            "G1 diagnostic only: provisional OANDA AU standard commission, one-tick "
            "slippage and 2x conversion stress; intraday sample excludes rollover."
        ),
    )
    config = SimulationConfig(
        starting_balance=Decimal("100000"),
        market_tradeable=True,
        maximum_holding_bars=3,
        gap_stress_price_buffer=tick * Decimal("10"),
        risk_policy=RiskPolicy(
            max_spread_by_instrument={name: max_observed_spread + tick * Decimal("4")}  # type: ignore[dict-item]
        ),
    )
    trigger = window[2].time + H1
    result = run_simulation(
        batch,
        _OneShotLedgerAudit(trigger, name, tick),
        spec,
        costs,
        config,
    )
    reconciliation = reconcile_simulation_accounting(result, batch, costs, spec)
    return {
        "instrument": name,
        "round_trip_created": len(result.trades) == 1 and len(result.fills) == 2,
        "commission_applied": result.commission_total > ZERO,
        "slippage_applied": result.slippage_cost_total > ZERO,
        "ledger_replay_passed": reconciliation.passed,
        "financing_excluded_intraday": result.financing_total == ZERO,
    }


def main() -> int:
    settings = Settings(
        execution_mode="practice",
        trading_startup_state="paused",
        broker_order_submission_enabled=False,
        practice_order_submission_approved=False,
    )
    if (
        settings.app_env != "development"
        or settings.execution_mode != "practice"
        or settings.trading_startup_state != "paused"
        or settings.broker_order_submission_enabled
        or not settings.practice_credentials_configured
    ):
        raise SystemExit("Safe development Practice configuration is required.")
    engine = create_database_engine(settings)
    if engine is None:
        raise SystemExit("Development database is unavailable.")

    try:
        with PracticeReadOnlyClient(settings) as client:
            account_currency = client.get_account_snapshot().currency
            specs = {
                spec.name: spec
                for spec in client.get_instruments()
                if spec.name in RESEARCH_INSTRUMENTS
            }
        if account_currency != "AUD":
            raise SystemExit(
                "The provisional AUD commission assumption does not match the account."
            )
        if set(specs) != set(RESEARCH_INSTRUMENTS):
            raise SystemExit("Practice research instrument metadata is incomplete.")

        with Session(engine) as session:
            batches = _load_private_batches(session)
        checks = [
            _audit_instrument(name, batches[name], batches, specs[name])
            for name in RESEARCH_INSTRUMENTS
        ]
        all_passed = all(
            all(value for key, value in result.items() if key != "instrument") for result in checks
        )
        print(
            json.dumps(
                {
                    "mode": "practice_read_only",
                    "broker_order_submission_enabled": False,
                    "scope": (
                        "bounded private-data diagnostic; not G1 acceptance or strategy research"
                    ),
                    "assumption_status": (
                        "provisional; account-specific fee tier, full financing, and slippage "
                        "remain unverified"
                    ),
                    "checks": checks,
                    "all_checks_passed": all_passed,
                },
                sort_keys=True,
            )
        )
        return 0 if all_passed else 1
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
