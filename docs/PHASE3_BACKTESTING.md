# Phase 3 — Historical backtesting and reports

Phase 3 remains an offline research library. S1 adds a persisted provenance
service around registered runs, but no API route, job worker, paper executor,
Practice mutation, or broker-order path.

## Inputs and reproducibility

`backend.backtesting.runner.run_backtest` accepts one immutable `CandleBatch`, a
frozen deterministic strategy, instrument metadata, explicit `SimulationCosts`,
and a `BacktestRequest`. It rejects missing quote-to-account conversion,
missing instrument spread limits, mismatched instrument metadata, non-monotonic
or unaligned candle timestamps, non-SHA-256 strategy parameter hashes, an
oversized dataset, and a gap-stress amount that does not align to display
precision.

The report records the dataset SHA-256 and source, instrument metadata and
revision, frozen strategy identity/version/parameter hash, fixed risk policy and
hash, all base cost inputs, cost and execution-stress definitions, chronological
and walk-forward bounds, trusted build revision when available, source
implementation hash, dependency-lock hash, deterministic bootstrap seed, and
the persisted trial count for registered runs.
Its report ID is stable for identical inputs and implementation files. The
implementation hash includes the experiment lifecycle, runner service,
simulator, risk, strategy, market calendar, data contracts, accounting, split,
metric, and export code.

The report also records the strategy's requested history lookback and the
configured maximum history. EMA baselines reseed from an SMA at the beginning
of that bounded trailing window; they do not retain an unlimited recursive
state.

All timestamps are UTC and all input candles must align to their declared
granularity. No random shuffling or future data fitting occurs. Strategy
parameters remain fixed for every split. The training range is an evaluation
range, not an automatic fitting job.

## Evaluation design

The default partition is chronological 60/20/20 training, validation, and
holdout. Embargo bars at validation and holdout boundaries are excluded from
trade evaluation but remain available as prior warmup history. Each simulation
starts flat; positions and pending entries do not carry between splits. The
split's ending timestamp is exclusive. Walk-forward reports use expanding
prior history and non-overlapping evaluation windows; only the base cost
scenario is repeated for those windows.

The final holdout stays sealed in every direct backtest report: reports contain
its bounds and a content hash, but no holdout metrics or trades. The request
schema does not accept an `inspect_holdout` flag. A one-time release record can
be created only for a frozen, persisted experiment after recent authentication
by its owner. The record authorizes a release but no HTTP result-access route
exists yet. New parameter sets require a new experiment and dataset holdout.
Direct unregistered runs report the trial count as unavailable rather than
accepting a caller-supplied count. Reports never promote or activate a strategy.

Dataset hashes include their accurately labeled price components and a
versioned FX market-calendar definition. The calendar distinguishes scheduled
weekly/explicit holiday closures from missing open-session bars; no candles are
inserted to fill either kind of interval. Scheduled closures preserve strategy
warmup, while any time discontinuity still expires pending entries and blocks
new entries on the reopening bar.

## Cost and execution scenarios

Every visible chronological split receives the same frozen strategy and a
no-trade control under these separate scenarios:

- Base configured costs.
- Commission, slippage, and financing multiplied by 1.5.
- Commission, slippage, and financing multiplied by 2.
- Caller-specified adverse price buffer for stops crossed at a bar open.
- Stale-quote stress beyond the fixed risk-policy maximum quote age.
- One additional bar of entry latency, with risk reevaluated at the eventual
  eligible fill.

Bid/ask observations are not scaled in the 1.5x and 2x scenarios, so the
observed spread remains embedded in executable prices. Spread attribution is
reported separately and is not subtracted a second time. Intrabar stop spread
attribution is `null` when OHLC data cannot identify the exact executable quote.
Gap-stress cost is reported separately from ordinary slippage. Unknown broker
financing schedules, rollover calendars, liquidity, partial fills, tick replay,
external cash flows, and a naive exposure-matched benchmark remain limitations.
The no-trade benchmark is always present and incurs no fill costs.

The simulator emits closed-bar equity snapshots, fills, trades, rejected-signal
reasons, gap counts, and explicit cost totals. Backtest orchestration independently
reconciles fill/trade totals to ending balance and NAV before accepting a case.
CSV/JSON export contains the immutable manifest, metrics, chronological trades,
equity points, and rejection reasons. The equity data can be charted by a later
UI phase; this phase does not add charts.

## Metrics and interpretation

Reports include ending balance/NAV, net P&L and return, realized and unrealized
P&L, commissions, financing, slippage, adverse-gap cost, spread attribution,
trade outcomes, expectancy, gross profit/loss and profit factor, drawdown,
exposure, turnover, rejection counts, UTC daily returns, longest losing streak,
data gaps, and monthly closed-trade P&L.

Daily Sharpe is unannualized with zero risk-free return and is omitted unless
there are at least 30 nonzero daily returns. A seeded circular block bootstrap
of daily returns reports a 95% interval only with at least 30 daily observations;
otherwise uncertainty is `inconclusive`. Registered runs use the database trial
count; unregistered runs identify that count as unavailable. No multiple-testing
correction is applied. A sufficient sample label is not evidence of profitability
and does not mean the plan's G2 research criteria passed.

## Safety and verification scope

All scenarios use the `simulation` execution mode and the independent risk
engine. Strategy code emits signals, not order payloads. No broker client,
credential, outbound request, or order submission is used. Practice-only
read-only access remains a separate subsystem; live mode is not implemented.

Automated coverage includes chronological split boundaries, embargo and
walk-forward separation, sealed/explicit holdout behavior, no-lookahead
simulation windows with warmup, seeded uncertainty, stale-quote and latency
stress, adverse gap attribution, accounting reconciliation, deterministic report
IDs, and evidence exports. Passing these tests validates software behavior only;
it does not pass the historical research screening in production_plan.md.
