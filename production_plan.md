OANDA Forex Lab — Production Implementation Plan
**Version:** 1.0 | **Date:** 24 December 2026 (Australia/Sydney)  
**Target:** Replit Agent, single-owner mobile-first Australian forex research application  
**Release scope:** Historical backtests + local paper simulation + OANDA v20 Practice. **No real-money trading.**

## 1. Agent execution contract

Copy this entire file into the root of a new private Replit project. Treat it as the source of truth. Build incrementally, not as a one-shot UI mockup. The product is a controlled trading research and execution simulator, not a passive-income guarantee. The owner must be able to operate it using an iPhone without a terminal.

**First actions:** inspect repository/runtime; create `AGENTS.md` with the non-negotiable rules below; create `IMPLEMENTATION_STATUS.md` mapping milestones to acceptance tests; initialize Git; scaffold Phase 0; run tests. Before each phase, state scope and dependencies. After each phase, run lint/typecheck/tests, show actual command results, update status and commit. Report failures honestly; never mark an unexecuted test as passing. Do not replace working code with stubs to make tests pass. Stop at any failed safety invariant.

### Non-negotiable requirements
- Default startup is **PAUSED**, with local simulator enabled for offline development and all broker order submission disabled. Credentials are not needed to develop or run unit tests.
- The only broker environments implemented in v1 are simulated and OANDA Practice. Hardcode an exact HTTPS host allowlist for Practice API and Practice streaming; reject arbitrary base URLs, redirects, live hosts, live modes and unexpected account IDs. Do not build an executable live adapter, real-money toggle, deposit or withdrawal feature.
- OANDA token and account ID must remain server-side. Never request real credentials in Agent chat, paste them into code, print them, expose via API, put them in screenshots or store them in the browser. Use Replit Secrets.
- A strategy emits an intent, not an order. All actions must pass independent deterministic risk checks and broker reconciliation. No strategy may import the broker transport directly.
- No doubling after losses, martingale, grid accumulation, unlimited averaging down, unbounded leverage, or AI-generated executable strategies. No autonomous strategy or risk-limit changes.
- All trading metrics must be attributable to actual simulated/demo fills, and all cost assumptions visible. Never fabricate data or profit. Separate historical, local paper and broker practice results.
- Do not publish, incur deployment charges, enter credentials or start demo order execution without owner approval. Implement and document those steps instead.
- Maintain an explicit emergency stop, durable pause latch, secret redaction, and single-executor lock across restarts.
- If a broker contract is unclear, consult its official documentation; fail closed rather than inventing fields. No test may access a live broker endpoint.
- Use typed interfaces, deterministic test fixtures, database migrations, dependency lockfiles and reproducible commands.

### Success definition
The owner can log in on an iPhone, ingest historical data, compare reproducible strategies, observe simulated and Practice execution separately, see exactly why a risk check blocked an order, stop automation, restart safely and export audit evidence. All critical safety tests must pass. A successful release only demonstrates working software, not a profitable strategy.

## 2. Scope and milestones

| Phase | Deliverable | Agent estimate* | Gate |
|---|---|---:|---|
| 0 | Scaffold, auth, config, environments, CI | 1–3 h | Safety configuration tests |
| 1 | OANDA read-only adapter, data ingest, metadata, fixtures | 2–5 h | Read-only practice smoke test or fixture proof |
| 2 | Shared strategy interface, simulator, risk engine | 4–10 h | Deterministic numerical tests |
| 3 | Backtest research and reports | 4–10 h | Leakage and accounting tests |
| 4 | Practice executor, reconciliation, recovery | 4–12 h | Fault injection and duplicate-prevention tests |
| 5 | Mobile dashboard and audit controls | 3–8 h | Responsive E2E flows |
| 6 | Integration, hardening, operations, deployment | 3–8 h | Full release checklist |
| 7 | Independent forward validation | 8–12+ weeks | Evidence review; no automatic live unlock |

*Rough development estimates assuming AI-assisted implementation, not guaranteed Replit Agent times or prices. Complexity, debugging, data access and test coverage can extend them. Build a minimal vertical slice first. Owner approves each paid resource. Replit Core credits, deployment compute, storage and Agent usage are different cost categories; check current dashboard estimates before publication.

## 3. Architecture and chosen stack

- Python 3.12, FastAPI, Pydantic v2 / pydantic-settings, httpx, SQLAlchemy 2, Alembic, psycopg, NumPy, pandas, pytest, Hypothesis, Ruff, mypy.
- Node 22 LTS-compatible runtime, React + TypeScript + Vite, Tailwind CSS, accessible components, TanStack Query, lightweight chart library (e.g. Lightweight Charts, subject to license review), Vitest, Playwright.
- PostgreSQL for durable records, jobs, leases and audit; local fixture data for unit tests; integration tests on disposable PostgreSQL. No Redis or separate message broker needed initially.
- Same-origin API and UI in production: Vite builds static assets, FastAPI serves them; route /api/v1 before SPA fallback. Use SSE for event updates, periodic snapshots on reconnect, no direct browser-to-broker connection.
- One Replit Reserved VM HTTP service hosting one FastAPI process plus supervised engine task and bounded backtest worker. One Uvicorn worker in v1, no reload on deployment. A DB advisory lock on a dedicated session prevents multiple active executors. Backtest jobs cannot monopolize execution heartbeat; dispatch CPU-heavy work to a bounded separate process with cancellation/time limits.
- Store durable data in PostgreSQL, not ephemeral deployment filesystem. Optional static versioned datasets in durable authorized storage, with exact checksums. Do not assume build files persist across releases.
- No external LLM API dependency: deterministic strategies and explanations first. Future AI research may summarize sanitized offline outputs, never issue orders or change limits.

```mermaid
flowchart TD
 UI[Mobile React dashboard] --> API[Authenticated FastAPI API]
 API --> DB[(PostgreSQL)]
 API --> JOB[Bounded backtest runner]
 DATA[Historical candles / practice quotes] --> NORM[Normalized market data]
 NORM --> STRAT[Versioned strategy]
 STRAT --> RISK[Independent risk policy]
 RISK --> OUTBOX[Durable order intent + reservation]
 OUTBOX --> EXEC[Single practice executor]
 EXEC --> BROKER[Practice endpoint only]
 EXEC --> RECON[Reconciliation + transaction cursor]
 RECON --> DB
 NORM --> JOB
 JOB --> SIM[Shared strategy and risk + simulated fills]
 SIM --> DB
 DB --> API
```

### Repository structure
```text
/
├── AGENTS.md
├── production_plan.md
├── IMPLEMENTATION_STATUS.md
├── README.md
├── .env.example
├── .gitignore
├── .replit
├── pyproject.toml
├── uv.lock
├── alembic.ini
├── migrations/
├── backend/
│   ├── main.py
│   ├── api/                 # routes, authentication, SSE
│   ├── core/                # configuration, logging, clocks, errors
│   ├── domain/              # immutable types, contracts, decimals
│   ├── brokers/            # base, mock, practice OANDA only
│   ├── market_data/        # historical ingest, validity, quote stream
│   ├── strategies/         # registry, indicators, versioned parameters
│   ├── risk/               # independent risk checks and reservation
│   ├── execution/          # intent state machine, broker reconciliation
│   ├── simulation/         # event clock, fill model, portfolio ledger
│   ├── backtesting/        # split, runner, reports, jobs
│   ├── storage/            # ORM and repositories
│   └── operations/         # lifecycle, monitoring, emergency stop
├── frontend/
│   ├── package.json
│   ├── package-lock.json
│   ├── src/{app,components,pages,api,hooks,types}/
│   └── tests/
├── tests/{unit,property,integration,contract,fixtures}/
├── scripts/{dev,build,run,verify,backup,restore}.sh
├── docs/{architecture,security,runbook,validation,api}.md
└── .github/workflows/ci.yml
```
Use lockfiles for chosen package manager. Do not add empty folders solely to match diagram; create as implemented. Use explicit imports and dependency injection, no hidden global broker instance.

## 4. Environment and credential boundaries

```dotenv
# .env.example — placeholders only
APP_ENV=development
EXECUTION_MODE=simulation
TRADING_STARTUP_STATE=paused
OANDA_PRACTICE_TOKEN=
OANDA_PRACTICE_ACCOUNT_ID=
DATABASE_URL=
SESSION_SECRET=
OWNER_PASSWORD_HASH=
# Optional first-owner bootstrap token (remove after setup).
# OWNER_SETUP_TOKEN=
APP_PUBLIC_ORIGIN=
LOG_LEVEL=INFO
```

- Execution modes are enum `simulation`, `practice`; deny all others at config parse. Historical jobs and local paper are separate run kinds inside simulation. In Practice mode, only read-only connectivity initially allowed; order capability must require an authenticated explicit arm action and all runtime readiness checks. Never use startup auto-arm.
- Fixed Practice REST origin: `https://api-fxpractice.oanda.com`. Fixed streaming origin: `https://stream-fxpractice.oanda.com`. Use validated relative endpoint paths; no caller-supplied URLs, no redirect following; TLS verification enabled. No general proxy or arbitrary HTTP endpoint.
- Startup: verify account appears in Practice account list and exactly matches configured ID, account currency and metadata. Require a dedicated Practice account not used by unrelated bots or manual trading. Account list access does not imply the token is read-only; treat it as high privilege.
- Use separate development and published deployment secrets; never copy real data/tokens to test fixtures. No front-end env variables containing broker token. If missing Practice credentials, show offline/simulation mode or failed readiness; don't attempt a fallback broker.
- Owner auth: single-user app; optional first-owner bootstrap requires a server-side `OWNER_SETUP_TOKEN` of at least 32 characters and can succeed only once. Generate an Argon2id password hash on the server and store it in the database; never hardcode or log a password or setup token. The database credential takes precedence over the legacy `OWNER_PASSWORD_HASH` fallback. Use Secure/HttpOnly/SameSite cookies in HTTPS deployment, short session expiry, logout/revocation, CSRF token plus origin validation on mutations; enforce HTTPS trusted proxy handling narrowly; no wildcard CORS. Rate-limit login and setup; use generic login errors. Optional MFA via vetted provider if affordable. No open registration, guest trading or unauthenticated admin endpoints.
- Never return raw broker requests, stack traces, tokens, cookies, connection strings or full account IDs. Redact headers and exception payloads. Log only masked accounts and internal job/intent IDs. Scrub all CI output; enable secret scanning, dependency audit. On accidental exposure, pause, revoke token at OANDA, replace secrets and reconcile.
- All UI command mutations authenticated, CSRF-protected, audited, idempotent by request ID. Confirm arm and flatten separately, require recent authentication for sensitive commands.

## 5. Broker adapter and market data

Implement `BrokerAdapter` functions with validated typed inputs/outputs: get_accounts(), get_instruments(), get_account_snapshot(), get_changes(since_transaction_id), fetch_candles(), stream_prices(), stream_transactions(), submit_practice_order(), get_order(), cancel_order(), close_trade(). Mock adapter satisfies same execution contracts without network. Broker is the source of truth for Practice balances, fills, trades, positions and financing.

| Purpose | v20 endpoint (under fixed Practice host) |
|---|---|
| Account list | GET /v3/accounts |
| Snapshot | GET /v3/accounts/{accountID} |
| Metadata | GET /v3/accounts/{accountID}/instruments |
| Incremental state | GET /v3/accounts/{accountID}/changes?sinceTransactionID=... |
| Candles | GET /v3/instruments/{instrument}/candles |
| Latest quotes | GET /v3/accounts/{accountID}/pricing |
| Price stream | GET /v3/accounts/{accountID}/pricing/stream (stream host) |
| Transaction recovery | GET /v3/accounts/{accountID}/transactions/sinceid?id=... |
| Transaction stream | GET /v3/accounts/{accountID}/transactions/stream (stream host) |
| Orders | POST /v3/accounts/{accountID}/orders |
| Order detail/cancel | GET /v3/accounts/{accountID}/orders/{orderSpecifier}; PUT .../{orderSpecifier}/cancel |
| Trade reduction/close | PUT /v3/accounts/{accountID}/trades/{tradeSpecifier}/close |

Verify exact schema, status codes, account-specific support and instrument permissions in official docs before implementing mutations. Use practice-only integration tests with owner-supplied credentials and explicit opt-in. GET tests may be run separately; order tests require separate authorization and dedicated account.

### Data model, ingestion and validity
- Initial research universe: EUR_USD, AUD_USD, USD_JPY; default EUR_USD only, M15 and H1; these are testing choices, not recommendations. Limit to a few instruments to manage data and compute cost.
- Fetch candle components `price=MBA` where available; keep bid, ask and midpoint OHLC separately. Request bounded pages (at most API-supported count), retain complete=true only in strategy evaluation, normalize UTC aware times, deduplicate instrument + granularity + candle start + source + alignment; pagination uses explicit boundary and overlap dedup; abort on non-advancing cursor. Pin daily alignment/timezone in manifest.
- Price stream is newline-delimited JSON over HTTPS/chunked transfer, **not** an exhaustive exchange tick feed. OANDA documents sampling up to four quote updates/second/instrument and regular heartbeats. Handle fragmented records, malformed payloads, disconnected streams and heartbeat timeout. Maintain last quote timestamp per instrument and last transport heartbeat separately.
- Store OHLC, volume/count, completeness, component/source, ingestion time and data revision. Use Decimal or explicit fixed precision at order/ledger boundaries; floats only for statistical indicators when tolerances tested. Validate OHLC relations, positive prices, monotonic times, non-crossed point quotes; do not compare unrelated candle highs as simultaneous quotes.
- Instrument pipLocation, displayPrecision, tradeUnitsPrecision, minimumTradeSize, marginRate and supported minimum stop distances come from metadata; never assume one pip is 0.0001 or all instruments trade integer units. Refresh at startup and on relevant errors.
- Store observed home conversion factors where required; account currency may differ from quote currency. Historical conversion must be as-of the simulated event (no future rates). Missing conversion or spread data blocks actionable results; optional rough midpoint-only research is explicitly labeled hypothetical and ineligible for gates.
- Never invent missing bars; classify expected session closures vs unexplained gaps. Use broker instrument tradeability and official market schedule, UTC internally, DST-safe Australia/Sydney display. Exclude invalid ranges or halt with data-quality report; no silence-filling.
- Reuse pooled HTTP client. Application budget initially 5 REST requests/sec and 1 new connection/sec, max 2 streams; these conservative app settings are below documented limits. Bounded exponential backoff with jitter for safe reads, 429 handling, timeouts, retries only for proven safe operations. Do not blindly retry orders after failure.
- Track dataset hashes, date range, provider, metadata revision and timezone. Use recorded authorized data for deterministic fixtures; synthetic fixtures must be labeled.

## 6. Domain contracts and persistence

`Candle`, `Quote`, `InstrumentSpec`, `PortfolioSnapshot`, `Signal`, `OrderIntent`, `RiskDecision`, `Fill`, `Trade`, `LedgerEntry`, `ExecutionEvent` are typed records. Every event has UTC time, mode, account scope, source, trace ID; immutable facts distinct from mutable projections. Money/units serialized as decimal strings; max precision documented. Timeframe and strategy versions immutable on existing runs.

`Signal`: strategy_id, strategy_version, parameter_hash, instrument, bar_end_utc, side (LONG/SHORT/FLAT), reason_codes, requested_stop_distance, optional target_distance, data_quality status. No account credentials, final quantity or broker URL. `OrderIntent`: unique intent ID, deterministic dedup key (mode/account/run/instrument/strategy/version/bar/transition), signed units, immutable risk policy version, stop level, estimated risk/notional/cost, validity deadline, state and broker client tag when supported.

Persist at minimum:
| Table | Key properties |
|---|---|
| accounts | mode and masked account reference, currency |
| instrument_specs | instrument + metadata revision |
| candles | unique normalized candle key and dataset revision; indexed date range |
| dataset_manifests | source, bounds, hash, gaps, alignment |
| strategies / strategy_versions | frozen JSON params, code/commit hash |
| risk_policy_versions | typed defaults, hash, owner approval |
| runs | mode, config hashes, status, seed, dataset, timestamps |
| backtest_jobs | queued/running/cancelled/completed/failed, limits, artifact refs |
| signals | unique run/strategy/instrument/decision key |
| risk_decisions | approved/blocked reason codes, inputs, computed caps |
| order_intents / outbox | unique dedup key, reservation, lifecycle, attempts |
| broker_transactions | unique account + broker transaction ID; raw sanitized fields |
| trades / positions / fills | broker or simulator IDs, quantities, realized/unrealized values |
| ledger_entries | immutable signed cash flows; external-flow classification |
| equity_snapshots | balance/NAV/margin/P&L by time, currency |
| runtime_control | paused/armed/fault, latch reason, daily loss anchor, version |
| reconciliation_state | checkpoint, last successful snapshot time, discrepancies |
| audit_events / sessions | owner actions with redacted context; session revocation |

Use transactional state changes with unique constraints, row locks for risk reservations, migrations, indexed access paths, explicit UTC timestamps and foreign keys. Do not use floating-point money in SQL. Keep mode/account/run segregation in every query. Append-only audit at application level; restrict DB permissions where possible; avoid calling it tamper-proof. Preserve failed experiments and losses. Export redacted evidence to CSV/JSON with manifest; document retention and historical data license constraints.

## 7. Strategy research framework

Implement `Strategy.on_bar(history_as_of_bar_end, portfolio_view, params) -> Signal | None` as deterministic pure logic. The engine invokes it only on newly closed valid bars. Warmup prevents signals on insufficient history; transformations cannot see future bars. Each strategy has schema, parameter bounds, units, explanation and tests; parameter changes create a new version and new evaluation run. No automatic activation of a backtest winner. One active execution strategy per instrument initially; comparison runs do not place orders. Conflicting intents resolve to no new exposure; exit/reduction intents take precedence, followed by reconciliation. No strategy can bypass risk checks.

Research baselines (illustrative hypotheses, not optimized settings; default to no-trade in Practice until owner chooses and arms a tested configuration):
| ID | Hypothesis | Example deterministic rules |
|---|---|---|
| NO_TRADE | Control baseline | Hold cash, zero fills and costs |
| EMA_CROSS | Trend hypothesis | Fast/slow EMA closed-bar crossover, symmetric enter/exit, ATR-based protective stop rule |
| RSI_REVERT | Mean-reversion hypothesis | RSI threshold crossing back into neutral range with non-trending regime filter; bounded holding interval and protective stop |
| DONCHIAN | Breakout hypothesis | Closed-bar price beyond prior N bars' high/low (exclude current bar from channel); opposite-channel/holding-time exit; protective stop |
| REGIME_FILTER | Research overlay | Volatility/trend classifications from trailing-only ATR and trend measures; reports blocked signals, cannot increase risk |

For reproducibility seed initial research parameters (e.g. EMA 20/50; RSI 14 with 30/70 thresholds; Donchian 20; ATR 14). These conventional illustrative values are not evidence of profitability. Freeze before holdout testing. Define each algorithm's precise indicator initialization, crossing equality, exit state, missing values, warmup length and symmetric long/short behavior in strategy documentation. Use only complete candles; on a signal at candle close, execution is no earlier than the next observable tradable quote/bar. No reinforcement learning, news scraping, high-frequency trading, multi-account copying or optimizer in MVP. Future optimization, if any, must be bounded, logged and confined to training data.

## 8. Independent risk engine

Risk limits are engineering controls for demo experiments, not financial recommendations or guarantees. Initial conservative simulation presets below use account currency and notional based on current simulated NAV; always choose the stricter of instrument/broker/application constraints. Never force a minimum trade that violates risk policy. Stop-loss estimates do not cap actual gap losses.

| Control | Starting demo research cap |
|---|---|
| Max estimated stop loss including costs per new trade | 0.25% of NAV |
| Aggregate estimated open + reserved stop risk | 0.5% of NAV |
| Daily equity loss from persisted day-start NAV, adjusted for external flows | 1% |
| Peak-to-current NAV drawdown across the run | 5% |
| Total gross notional including pending/reserved exposure | 1.0 x NAV |
| Positions | 1 simultaneous position; 1 per instrument |
| Order attempts | 5 per UTC day; count reservations/unknown submissions |
| New positions after startup or reconnect | Block until fresh quote, reconciled snapshot, healthy DB, clock and explicit armed state |
| Quote age while market tradeable | Max 10 seconds; heartbeat age max 15 seconds |
| Margin utilisation | <= 20% after estimated order; block if broker data missing |
| Spread | Instrument-specific explicitly configured maximum; no new orders until calibrated with observed spread |
| Consecutive losses | Pause after 3 closed losing trades; latch, review before reset |

Daily anchor uses UTC (show Sydney equivalent); persist prior-day close/start snapshot, require trustworthy anchor before new exposure. If day boundary lacks a reliable quote/account snapshot, stay paused until established without erasing losses. Drawdown high-water mark persists across restarts, never reset automatically after a loss. Manual resets require justification, timestamp, audit event and a new run/policy; no increase in risk settings while armed. Enforce all caps on initial intent and again immediately before submission.

Sizing calculation in account currency:
1. Determine stop distance in quote price units and cost/slippage buffer. If invalid or absent, reject. Validate instrument tick/stop constraints. Do not treat a target return as a sizing input.
2. Convert per-base-unit adverse movement and estimated transaction costs using conservative as-of quote-to-account conversion, accounting for side and charges.
3. max_units = floor_to_trade_units_precision(allowed_loss / estimated_loss_per_unit). Further cap by notional, margin, open/reserved risk and available liquidity assumptions; round **down** and re-evaluate. If rounded units less than minimum, reject.
4. Round stop to valid price precision conservatively, then re-evaluate estimated maximum loss. Do not double count spread if entry and exit sides already incorporate it.
5. Persist immutable decision with code, timestamp, policy hash, projected exposure and residual budget; reserve risk atomically. Only release after terminal state proven.
6. Independently check market tradeable, authenticated owner state, allowed instrument, freshness, exposure snapshot, spread, stop attachment, duplicate key and all caps.

Risk reason codes: PAUSED, MODE_DENIED, STALE_QUOTE, STREAM_LOST, UNKNOWN_ORDER, ACCOUNT_MISMATCH, DATA_GAP, NO_STOP, INVALID_SIZE, MIN_SIZE, DAILY_LOSS, DRAWDOWN, EXPOSURE_LIMIT, MARGIN_LIMIT, SPREAD_LIMIT, DUPLICATE, NO_CONVERSION, DB_UNAVAILABLE, CLOCK_SKEW, STRATEGY_CONFLICT. Distinguish blocked entries from permitted risk-reducing exits. Failure to attach or verify broker-side stop halts new exposure and triggers reconciled remediation/notification; never silently leave an unprotected position. Protective stops are not guaranteed filled at specified price.

## 9. Event-driven historical simulator and paper execution

Use the **same** signal, risk and order-intent code for backtests, local paper and Practice. Inject clock, market source, fill adapter, broker account projection. Separate paper ledger from broker account. Event ordering: ingest valid closed bar -> strategy -> risk/reserve -> pending intent -> next eligible quote/bar -> fill/reject -> ledger/portfolio update -> mark to market -> risk monitoring. Model a broker-like netting policy; no unsupported hedging/reversals. Explicitly split reversal into confirmed close followed by a new independently approved intent, if allowed.

- Buy at ask, sell at bid; long closes at bid, short closes at ask. Entry on next tradable price, adverse slippage configurable; use quote side OHLC for stop/limit evaluation. If stop and target both touched in one bar with ambiguous order, use adverse-first assumption or report optimistic/pessimistic bounds; never assume hindsight-favorable sequence.
- Gapped stops fill at first available modeled executable price, potentially worse than stop. Market closures do not imply fills. Quotes may be sampled, fills uncertain, liquidity limited. Include rejected orders, delayed execution and partial fills if modeled; if unsupported, explicitly mark limitation and stress-test. Never present candle backtests as tick replay.
- Model spread from bid/ask data, slippage scenarios, commissions where account pricing applies, financing/rollover including schedule and multi-day charges if applicable, conversion, and leverage/margin constraints. Obtain actual fee schedules and retain version; where unknown, label estimates and run stress scenarios. No omitted cost treated automatically as zero for promotion.
- Portfolio: balance = initial cash + external flows + realized P&L - commissions/financing/other charges (avoid double counting financing already in signed ledger); equity/NAV = balance + unrealized P&L using executable exit side and account currency conversion. Stop estimate is separate from equity. Independently reconcile fills -> trades -> ledger -> equity. Do not realize P&L on opening except costs.
- Historical and paper clocks never use wall time for strategy features. Record time zone, seeded randomness, dataset SHA-256, code git SHA, strategy/risk versions, split, cost configuration, fill-model revision and runtime dependencies.
- Golden arithmetic fixture: long 1,000 EUR/USD units at ask 1.1002, exit bid 1.1010, gross realized 0.80 USD before other costs, assuming USD account. Short 1,000 units at bid 1.1000, exit ask 1.0992 = 0.80 USD. At USD/AUD conversion 1.5 AUD per USD (synthetic fixed example), 0.80 USD becomes 1.20 AUD before costs. With 0.10 USD total additional fees, net 0.70 USD. Add corresponding negative, zero, gap, rounding and currency cases.
- Counterfactual report includes no-trade and naive exposure-matched baseline with identical costs if defined. Show difference in net return and drawdown, not annualized fantasy returns from short samples.

### Backtest workflow
1. Owner selects immutable dataset, strategy versions, time range, starting simulated capital, fixed policy, cost assumptions.
2. Background job validates data and quotas (e.g. 3 years M15 per instrument initial cap, one running job, configurable maximum memory/time); generates manifest and results, cancellable without affecting paper engine.
3. Chronological training/validation/holdout (e.g. 60/20/20), with embargo/warmup handling to avoid overlapping outcomes; no shuffle; training-only fitting. Use rolling or expanding walk-forward windows with non-overlapping evaluation intervals; allow training-side prior history for indicators, but no future labels or carryover trades unless explicitly simulated consistently. Lock final holdout before inspection.
4. Run cost scenarios base, 1.5x and 2x variable costs plus adverse gap/stale/latency scenarios. Report each separately and preserve all trials. Do not select parameters using holdout results; if changed, retire that holdout and obtain fresh evaluation data.
5. Summaries: start/end equity, net P&L, realized/unrealized, fees, spread/slippage/financing components, trade count, wins/losses, average win/loss, expectancy, gross profit/loss, profit factor (undefined if no losses), max peak-to-trough drawdown, exposure, turnover, rejected signals, daily returns, Sharpe only with stated frequency/risk-free assumption and sufficient nonzero sample, longest losing streak, data gaps, stability by instrument/regime/time. Use cash-flow adjusted return if external flows; never annualize tiny samples by default.
6. Show equity + drawdown charts, trade distribution, chronological trade list, execution assumptions and validation badges with evidence; downloadable manifest and CSV. Compute uncertainty using dependence-aware block bootstrap of daily returns or time blocks; insufficient data = inconclusive. Track multiple-testing/selection bias, number of trials and out-of-sample degradation. Negative results retained.

## 10. Practice execution and fault tolerance

### Order lifecycle
`CREATED -> BLOCKED | RESERVED -> SUBMITTING -> ACKNOWLEDGED | UNKNOWN | REJECTED -> WORKING | PART_FILLED -> FILLED | CANCELLED | EXPIRED`.
Use legal transitions dependent on broker semantics; an acknowledgement is not a fill. Multiple transaction events can occur in one response; process each once. Some market orders reach fill/cancel immediately; tolerate documented responses. Persist intent and risk reservation before sending, plus request identity and attempt state. A crash after external side effect but before commit is UNKNOWN, never a reason to auto-replay.

- Use supported clientExtensions/client ID (with dedicated account compatibility verified; not assume available for MT4-linked accounts) for correlation. Broker client IDs are not a substitute for server idempotency guarantees. If reliable correlation unavailable, practice execution remains disabled until safe recovery path established.
- Submit market order with verified side and signed units, explicit timeInForce (e.g. FOK if applicable), positionFill rules consistent with account policy, adverse-price bound if supported, protective `stopLossOnFill` as appropriate, optional target. Round fields per metadata. Validate broker stop constraints and account capabilities. Do not inject arbitrary order JSON from UI.
- Before start: acquire single DB session lock, recover incomplete intents, obtain account snapshot and current transaction cursor, replay missing transactions and align account projection. Poll changes from last persisted ID; stream supplements latency. Use unique broker transaction key, atomic ledger/projection+cursor commits, tolerate duplicates and reconnects; never advance cursor past unprocessed events. Do not infer contiguous integer IDs or rely on numeric ordering without documented semantics.
- On timeout/5xx/malformed response after mutation: set UNKNOWN, hold reservation, freeze all new exposure, query transaction history/order details and account snapshot for evidence. If ambiguity remains, require manual review and owner action in OANDA Practice interface; no auto-resubmit or automatic unlock. Rate-limit recovery calls.
- Periodically compare local positions, open orders, trades, NAV, account changes and pending reservation state with broker. Any unexplained external action/drift -> fault latch, stop new exposure, show reconciliation report. Dedicated account reduces conflicts but cannot eliminate them.
- No background task may submit after losing DB lease; verify control generation before each dispatch and handle already in-flight request as UNKNOWN. On process shutdown, stop intake, await bounded reconciliation, persist state and release lock. Restart never arms automatically. Use bounded queues and task supervision; failure of any required component pauses execution.
- **Pause:** stop new exposure immediately locally, persist latch, leave existing protective stops intact, report open trades and pending intents. In-flight or broker pending operations may still execute; surface this clearly.
- **Emergency stop:** persist stronger fault latch, stop new entries; list and attempt cancellation of verified app-owned exposure-increasing pending Practice orders with reconciliation; report unresolved orders and connectivity. Do not claim closed when broker unreachable.
- **Flatten Practice account:** separate owner-approved, recently authenticated action with visible scope and confirmation; reconcile, cancel app-owned pending entries, reduce/close confirmed bot-owned trades by broker trade ID, recheck result. Do not open offsetting positions or touch unrelated/manual trades. If attribution unclear, stop and direct owner to OANDA Practice UI. If app unavailable, owner must use broker directly.
- Heartbeats, backpressure, DB outage and clock drift fault scenarios must be tested. No automated real-money engagement under any circumstances in v1.

## 11. FastAPI interface

Use typed Pydantic contracts and generated OpenAPI. Responses expose `request_id`, timestamp, mode, run_id when applicable, and data; error codes machine-readable, no raw internal exception. Pagination cursor validated; enforce body/query limits. Deny cross-mode resource access. Example endpoints:
| Method / route under /api/v1 | Purpose |
|---|---|
| POST /auth/login, /auth/logout; GET /auth/me | Session |
| GET /system/status | Mode, state, market status and data health |
| GET /accounts/summary | Source-labeled balance, NAV, margin, exposures |
| GET /market/instruments; /market/candles | Cached metadata and candles |
| POST /datasets/ingest; GET /datasets | Cancellable authorized ingestion jobs |
| GET /strategies; POST /strategies/{id}/versions | Frozen test configurations |
| GET /risk/policy; POST /risk/policy/versions | Paused-only policy revisions |
| POST /backtests; GET /backtests/{id}; POST /backtests/{id}/cancel | Job lifecycle |
| GET /backtests/{id}/trades; /metrics; /export | Results + provenance |
| POST /engine/arm; /pause; /emergency-stop | Audited commands |
| POST /engine/flatten-preview; /flatten-confirm | Scoped, expiring confirmation token |
| GET /orders; /trades; /positions; /risk/decisions | Paginated execution and risk |
| GET /reconciliation; /audit; /events | State discrepancies and SSE |
| GET /health/live; /health/ready (outside /api/v1 acceptable) | Minimal non-sensitive health |

All financial quantities in API schemas are decimal strings or null, never NaN/Infinity. Reject arbitrary script, URL, broker credentials or shell input in APIs. Use 401/403, 409 for state/duplicate conflicts, 422 for validation, 429 throttling. SSE authenticates same-origin session, limits per-owner connections, supports Last-Event-ID or re-fetch on gaps; heartbeat messages are not market prices. Never expose tokens in URLs.

## 12. Mobile dashboard (iPhone-first)

Design a distinct, calm financial research workspace: system font, accessible contrast, restrained blue accent, green/red only alongside text/sign/pattern, readable large numbers, 44px touch targets, no horizontal page scroll. Use 390px width as primary design target, verify 320px through desktop, safe-area insets, light/dark themes, keyboard and screen-reader labels. Avoid promotional badges such as guaranteed earnings or invented performance.

Navigation: Overview | Research | Activity | Controls (bottom tabs on phone, sidebar desktop).
- **Overview:** persistent SIMULATION / OANDA PRACTICE label, status and timestamp, equity balance and NAV clearly separated, net realized/unrealized P&L, equity/drawdown chart, margin and risk remaining, open orders/trades, stale-data banner. Avoid showing cached numbers as live; on disconnection dim with last update.
- **Research:** dataset coverage/quality, strategy parameters with description and units, chronological split, fees, run/cancel buttons, progress, compare table with uncertainty and risk metrics, individual trade details, export. Evidence and limitations visible beside each result.
- **Activity:** trades, fills, intent states, risk rejections and audit log; filter by mode/time/strategy, unique transaction reference and source.
- **Controls:** show hard limits, remaining budget, paused/armed/fault meaning, connection/reconciliation state, clear start conditions. Sticky Pause button; emergency stop accessible within one tap confirmation. Show possible existing positions and in-flight operations before and after command. Separate flatten with scope and confirmation; UI must wait for server result, use explicit pending and partial-failure state. Show setup instructions instead of secret fields.
- **Login and empty states:** realistic fixture option labelled synthetic; no credentials prompts beyond app authentication. Loading/error/no-data states, no fake chart. Account IDs masked.
- Verify browser back/forward, network loss, orientation, safe area, session timeout and large text zoom. Optional installable web app only after security review; no service-worker caching of authenticated financial or secret data.

## 13. Testing and acceptance criteria

All tests runnable locally without broker access or secrets. Use deterministic fake clock, seed, sanitized recorded schemas and synthetic market scenarios. Block external network in default test suite. Integration with real Practice separate explicit `RUN_PRACTICE_READONLY_TESTS=1`; mutations require additional owner approval and isolated Practice account.

| Suite | Required acceptance checks |
|---|---|
| Config/security | Reject live mode, live hosts, URL injection/redirects; missing token safe; unauthenticated mutations 401; CSRF/replay defenses; no token in bundle, logs, API or fixture; no default password |
| Data | Candle pagination no duplicates/gaps hidden; incomplete bar no signal; timestamps UTC/DST; bid/ask validation; stale per instrument; JPY pip and fractional units; missing currency conversion |
| Strategy | Warmup, boundaries, cross/exit semantics, flat and conflicting signals; append future data does not change earlier signals; same seed + input = identical outputs |
| Risk | Long/short sizing, stop distance, rounding and minimum units; risk reservation over concurrency; drawdown/daily anchor durable; every entry path denies stale/missing data; no cap bypass via UI or direct API |
| Simulator | Golden arithmetic above; spread cost flat-market loss; fees/financing; partial/gap behavior; ambiguous bar adverse assumption; no lookahead; P&L/NAV invariants, currency conversion and external flows |
| Broker contract | Auth, request shapes, error parsing, 401/429/5xx, timeout, malformed data, complete/partial transactions, heartbeat loss, uncertain submission; no live destination |
| Reconciliation | Replay duplicate/out-of-order events, crash during send/commit, lost ACK, cursor recovery, manual broker action, protective-stop failure; no duplicate exposure |
| Concurrency | Two processes compete for lock; one executor only; lock loss blocks next send; double click arm/flatten; pause during submission |
| API/DB | Migrations on empty DB and previous version; transaction rollback, cursor paging, state transitions, cross-mode isolation, export redaction, DB unavailable read-only degradation |
| Frontend | Phone/desktop responsive, login, no-data, filter, research/cancel, blocked arm, pause, emergency stop, stale banner, explicit mode, error/session recovery |
| Ops | Startup paused, restart with open positions, backup/restore to test DB, graceful termination, deployment health, alert failure, worker job resource cap |

Numeric property tests: reserves never exceed policy for accepted entries; same input future suffix cannot change past signals; quantity rounding never increases computed admissible risk; zero trades implies no trade costs; replay transaction twice produces same ledger; all submitted intents have prior recorded approval; no simulated fill earlier than signal availability; equity identity within documented Decimal rounding tolerance.

Enforce >90% branch coverage for deterministic risk, config safety and execution state modules, and >=80% backend line coverage overall; coverage is supplemental, failure-path tests mandatory regardless of percentage. CI: lint, format check, typecheck, pytest unit/property/integration, frontend lint/typecheck/test/build, Playwright smoke, migration checks, secret scanner, dependency audits (document triage of vulnerabilities). Use a CI PostgreSQL service; no broker token in CI. Do not weaken assertions to meet gate. Include actual test logs/artifacts and a reproducible test command in README.

## 14. Replit development, deployment and operations

Use current Replit project tooling and lockfiles; verify supported runtime versions before pinning. Provide executable scripts:
- `scripts/dev.sh`: validate configuration, start FastAPI and Vite dev proxy in same project; no broker mutations, clean shutdown.
- `scripts/build.sh`: locked Python deps (e.g. uv sync --locked) + npm ci + npm run build; copy frontend dist to served static directory; no secrets required.
- `scripts/run.sh`: validate config; `alembic upgrade head` under migration lock with backup plan; exec Uvicorn on 0.0.0.0 and configured published port, one worker, no reload. Supervise background jobs inside lifecycle; use explicit engine health.
- `scripts/verify.sh`: all offline tests/lint/type/build.
- `scripts/backup.sh` and restore instructions: encrypted authorized destination, no tokens, verify restore to separate test DB, owner approves retention/storage; if managed DB uses provider export/backup rather than pg_dump, document supported method.

Configure .replit entry/port mapping and deployment build/run in current Publishing UI. Use same-origin frontend production, HTTPS, proper trusted proxy config, secure cookies, no dev debug route. Deploy via **Reserved VM**, not Autoscale for persistent background engine. Avoid multiple published projects sharing one execution account. Validate persistent database resource and published DATABASE_URL, migration behavior, secrets and size quotas. Do not assume workspace database equals deployment database. Use private deployment if supported and still require application auth. Confirm cost and publishing approval from owner. A Reserved VM is not a guarantee of no downtime.

Owner setup:
1. Create private Replit project, provide this spec to Agent, implement phases and run verification without credentials.
2. Obtain compatible OANDA Australia v20 Practice account and generate Practice token through account management portal; verify division and API agreement. Do not create or fund live account for this release.
3. Add Practice token, selected Practice account ID, session secret and DB configuration via Replit Secrets; use strong unique owner credentials. Verify secrets are configured for published environment separately. Rotate token if accidentally disclosed.
4. Start read-only health check. Confirm account identity, currency, instrument permissions, market data, positions and zero unintended orders; unknown account state blocks execution.
5. Run offline backtests and paper mode; review assumptions, results, faults. Publish only after owner approval; demo order automation requires arm after readiness checks.
6. On iPhone, open deployment HTTPS URL, log in and optionally add to home screen. Verify dashboard in Safari. Review limits and controls before each Practice experiment.
7. Schedule operational review; monitor spend and disable paid VM when no longer testing, after pausing and reconciling Practice account.

Monitoring:
- Structured logs: trace, event, code, mode, timestamp, state, masked account, latency; no payload secrets; rotate logs/retention (initial 30 days logs, durable audit per retention plan).
- Metrics: heartbeat age, quote freshness, reconnects, request errors/429, DB lease, job lag, outstanding UNKNOWN intents, reconcile drift, blocked signals, exposure, margin, loss latch, DB usage and host resource usage.
- Alert on fault latch, unknown order, missing stop, stale connection and risk breach. In-app first; optional email/Telegram alerts with server-only token and minimized content after owner opt-in. Alerts are not a risk-control dependency; failure visible.
- Health live reports process availability; ready reports service dependencies and data state separately from engine status; paused is a valid ready API state. Status distinguishes session closure from outage. Backtest resource caps cannot starve engine.
- Incident playbook: pause, check Practice account directly, identify open/pending orders, reconcile, preserve audit, patch/test offline, restart paused, owner reviews before re-arm. Do not claim stop/flatten succeeded without broker proof.
- Rollback: tag each release, retain previous build, review compatible migrations; backup before destructive schema changes (prefer expand/contract); restore only with engine paused and re-reconcile broker state. Never restore a stale order outbox and blindly resend.
- Cost dashboard/manual monthly review: Agent usage, VM, database/storage, optional alerts. Set owner-approved budgets and quota alerts; never charge automatically or use uncontrolled loops.

## 15. Validation gates and release policy

All gates sequential and evidence-based. No gate may automatically enable real-money trading. App must reject live operation at runtime even if every research threshold passes. A future live system would require a separate project/specification, independent review, separate credentials and explicit owner decision; this plan deliberately contains no live execution adapter. Leveraged forex CFDs can lose money rapidly; demo fills and historical tests do not verify real-world performance. Do not risk emergency savings or money needed for living expenses.

### G0 — Engineering and isolation
PASS requires: all tests run, no critical or unresolved high-severity security/safety defects, practice-only host/mode tests, credential leak scan, correct auth, migrations, single executor, fail-closed readiness, successful offline recovery drill. Evidence: CI logs, dependency versions, threat model, test report, safety review.

### G1 — Data and accounting
PASS requires: datasets meet coverage and quality criteria, reproducible artifacts/metrics, bid/ask and applicable fees/financing/conversions captured or conservatively estimated with uncertainty, independent ledger recomputation within tolerance, adverse gap modeling, no lookahead detected. Incomplete assumptions = FAIL/INCONCLUSIVE.

### G2 — Historical research
Proposed **minimum research screening**, not guarantees and not an invitation to trade: at least 2 years of quality historical observations covering differing conditions when available; untouched final holdout plus walk-forward; at least 100 closed out-of-sample trades across non-overlapping evaluation periods (otherwise inconclusive, extend data/time, never force trades); positive aggregate net holdout expectancy after costs; no dependence on one exceptional trade/month without explanation; 5% research drawdown cap respected; stress costs (1.5x and 2x) and report adverse scenarios. Require evidence of positive net performance under 1.5x variable costs, and in 2x scenario no risk-cap breach. Record uncertainty incl. dependence-aware confidence intervals and number of trials; if lower confidence bound of net expectancy nonpositive, mark edge unproven. A strategy failing any criterion remains research-only. Do not tune thresholds to make historical pass.

### G3 — Independent Practice forward test
Require at least 8–12 weeks and >=100 closed Practice trades using frozen strategy/policy (or longer if fewer trades occur; no forced turnover). Record all signals, blocked orders, actual Practice fills, fees, spread and slippage; compare with backtest uncertainty, forward net expectancy, drawdown and market regimes. No unresolved drift, duplicate entries, unprotected positions or unexplained missing transactions. Require within predeclared daily/drawdown cap thresholds, positive net forward expectancy and uncertainty review; any changes reset forward validation. Practice may never match live liquidity/slippage; even an apparent statistical edge can decay. Document actual elapsed time and sample count; do not compress evidence.

### G4 — Operations and independent review
Owner or independent reviewer inspects code, journal, failures, test reproducibility, security, broker account agreement and Australian CFD risk disclosures. Conduct recovery drills: forced disconnect, crash during submission, duplicated events, database outage, stale quote, emergency stop and restore. Confirm owner can operate pause and use broker interface if app fails. Record signed-off risks/limitations. Failure or inconclusive -> maintain simulation/practice only.

### G5 — Future live consideration (OUT OF SCOPE)
No implementation or deployment. Even with prior gates passing, obtain independent financial and security advice as appropriate; assess costs, suitability and ability to lose capital; confirm Australian account rules and broker/API permissions. Require a separate design and threat model, governance review, separate deployment/account and explicit opt-in. Never equate a backtest or demo profit with permission to risk money. Reject any request to auto-promote from demo, set deposit targets or pursue a guaranteed return.

## 16. Definition of done and handover checklist
- [ ] Code and documentation committed; pinned dependencies and deploy scripts reproducible.
- [ ] Browser UI verified at iPhone and desktop widths; app works without credentials.
- [ ] Auth, CSRF, secret protection and practice-only host allowlist verified.
- [ ] All risk rules enforced in server-side engine, including concurrency and stop latch.
- [ ] All strategy baselines deterministic and testable, including no-trade.
- [ ] Historical data ingestion with provenance; simulator and report reproducible.
- [ ] Spread, currency, fees, financing, gap assumptions visible and independently verified.
- [ ] Local paper execution separate from OANDA Practice; no live adapter exists.
- [ ] Practice read-only and authorized mutation tests distinguished; skipped tests marked.
- [ ] Reconciliation, recovery, duplicate prevention, emergency stop and flatten tested.
- [ ] Database migrations, backup/restore drill, monitoring and runbook complete.
- [ ] Deployment approved by owner; published secrets and DB verified; startup paused.
- [ ] All failed/inconclusive validation gates documented; no real-money promotion.
- [ ] Handover: README, architecture, security, API docs, runbook, validation report, implementation status, test output, known limitations, estimated ongoing costs.

## 17. Official reference links and verification notes
Checked public documentation on 24 December 2026; verify exact endpoint fields, account eligibility and Replit resources again when implementing. These sources inform integration requirements; the architecture, test thresholds, estimates and risk presets above are proposed design decisions, not broker requirements or investment advice.

- OANDA Australia, v20 REST API and Practice: https://www.oanda.com/au-en/trading/platforms/rest-api/
- OANDA v20 getting started: https://developer.oanda.com/rest-live-v20/introduction/
- Development guide, environment URLs and rate limits: https://developer.oanda.com/rest-live-v20/development-guide/
- Authentication and token handling: https://developer.oanda.com/rest-live-v20/authentication/
- Connection and incremental state best practices: https://developer.oanda.com/rest-live-v20/best-practices/
- Pricing/streaming (sampled stream and heartbeat): https://developer.oanda.com/rest-live-v20/pricing-ep/
- Endpoint reference to consult during coding: https://developer.oanda.com/rest-live-v20/instrument-ep/ ; https://developer.oanda.com/rest-live-v20/account-ep/ ; https://developer.oanda.com/rest-live-v20/order-ep/ ; https://developer.oanda.com/rest-live-v20/transaction-ep/ ; https://developer.oanda.com/rest-live-v20/trade-ep/
- Replit deployment types: https://docs.replit.com/features/publishing/deployment-types
- Replit publishing: https://docs.replit.com/learn/projects-and-artifacts/replit-deployments
- Replit Secrets: https://docs.replit.com/core-concepts/project-editor/app-setup/secrets
- Replit pricing (check owner's actual plan/usage): https://replit.com/pricing

## 18. First prompt for Replit Agent
> Read production_plan.md in full. Treat its demo-only and fail-closed safety rules as hard constraints. Do not implement live trading or request real credentials. Inspect project, generate AGENTS.md and IMPLEMENTATION_STATUS.md, then implement Phase 0 and a minimal offline vertical slice: authenticated UI, synthetic dataset, no-trade + one deterministic strategy, risk engine, simulated backtest with cost accounting and automated tests. Run verification and show actual results before advancing. Implement later phases in the listed order, commit at each gate, and keep the owner informed about costs or decisions. Stop if safety tests fail. Never invent data, pretend an endpoint works, or treat demo returns as proof of future income.
