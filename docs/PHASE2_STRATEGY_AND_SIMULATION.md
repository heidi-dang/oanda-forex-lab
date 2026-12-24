# Phase 2 strategy and simulation contract

Phase 2 is offline research only. Strategy code produces immutable signals with
no quantity, account identifier, URL, or broker action. The simulator accepts
synthetic or previously stored candles and never instantiates the Practice
transport. The risk evaluator rejects Practice mode; its only approved entries
are local simulation decisions.

## Strategy definitions

All strategy evaluations use complete, valid, UTC candles through the requested
bar end. The simulator passes a truncated trailing history, so a strategy cannot
inspect future candles. A timestamp gap or missing price component resets the
indicator warmup sequence. Strategy parameters are frozen and SHA-256 hashed.
Signals do not claim profitability.

Strategy history is bounded. The EMA baselines re-seed from an SMA at the first
bar in each finite trailing window, so they are a bounded-window approximation
of recursive EMA history rather than an unlimited historical state. The
required warmup length and configured maximum history length are reported in
backtest provenance; changing either changes the experiment.

| Strategy | Deterministic rule |
| --- | --- |
| `NO_TRADE` | Returns no signal; control runs have no fills or costs. |
| `EMA_CROSS` | EMA initializes with an SMA seed, then uses `2/(period+1)`. A fast/slow crossing enters symmetrically; the opposite crossing exits. ATR is the simple mean of the latest true ranges; the default stop distance is 2 ATR. |
| `RSI_REVERT` | RSI uses a Wilder average seeded from the first period of gains/losses. It enters after RSI crosses back through 30/70, only when fast/slow trend separation is within 0.5 ATR. It exits at RSI 50 or after 96 bars; default stop distance is 1.5 ATR. |
| `DONCHIAN` | The close must strictly exceed the prior 20 complete bars' high or low; the current bar is excluded. Opposite-channel exit, a 96-bar maximum hold, and a 2 ATR stop are used. |
| `REGIME_FILTER` | A trailing-only fast/slow EMA distance divided by ATR classifies `RANGE`, `TRENDING`, or `UNKNOWN`. The default permits only `RANGE`; insufficient warmup blocks entries. It cannot change position size and never blocks a risk-reducing exit. |

The illustrative periods and thresholds are research parameters, not a
recommendation or evidence of an edge. No optimizer or automatic promotion is
implemented.

## Risk policy

The Decimal-only policy enforces the plan's hard upper limits: 0.25% estimated
loss per trade, 0.5% aggregate risk, 1% daily loss, 5% drawdown, 1x gross
notional, 20% margin utilization, one position, five attempts per UTC day,
10-second quote age, and a pause after three consecutive losses. Limits cannot
be increased above those caps. Risk sizes are rounded down to instrument
precision and rejected when below minimum size.

Every new entry requires a stop distance, current quote and spread, account
conversion, instrument limits, tradeability, and explicit instrument-specific
spread calibration. An empty spread policy blocks all entries. Missing
conversion or margin data blocks entries. Daily and run drawdown calculations
subtract the supplied external flows. A `FLAT` signal is separately identified
as risk reducing. The local simulator supplies no broker account, database, or
stream dependency because no broker execution is possible in this phase.

## Simulator event and cost rules

The simulator evaluates a strategy after a valid candle closes, rechecks risk,
then fills no earlier than the next bar open. Long entries use ask; short entries
use bid. Long exits use bid; short exits use ask. Stop triggers use the
executable exit side. A stop crossed at the bar open fills at that adverse open;
an intrabar stop fills at the stop price, with configured adverse slippage.
OHLC data cannot identify an intrabar event timestamp, so such fills use the
candle interval start and the result says so.

Account currency, quote-to-account conversion, commission, slippage, financing,
and a human-readable assumption label are explicit inputs. Missing conversion
fails before a run. If financing is nonzero, the run also requires a maximum
holding horizon; the simulator charges financing per held bar and exits at the
next bar open after the horizon. These inputs are modeled estimates unless the
owner supplies a verified fee schedule. No actual OANDA fee schedule is bundled.

Each result reports source, dataset hash, account currency, fills, trades,
rejections, balances, NAV, component costs, mark time, and assumptions. The
current simulator does not model partial fills, liquidity limits, explicit
external cash flows, or tick-level replay. Synthetic fixtures are labeled, and
these results are not performance claims.
