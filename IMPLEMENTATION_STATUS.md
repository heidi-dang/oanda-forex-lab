# Implementation status

Source of truth: [`production_plan.md`](production_plan.md), version 1.0.
No Practice credentials are required for development or offline tests.

## Phase gates

| Phase | Scope | Acceptance gate | Status |
|---|---|---|---|
| 0 | Scaffold, owner authentication, fail-closed configuration, environments, CI | Safety configuration tests and offline verification | PASS |
| 1 | Read-only OANDA Practice adapter, data ingest, metadata, fixtures | Read-only Practice smoke test, historical pagination, and fixture proof | PASS — actual H1 history retrieved after backward-pagination fix |
| 2 | Strategy interface, simulator, independent risk engine | Deterministic numerical tests | PASS |
| 3 | Historical backtesting and reports | Leakage and accounting tests | PASS |
| 4 | Practice executor, reconciliation, recovery | Fault-injection and duplicate-prevention tests | PASS |
| 5 | Mobile dashboard and audit controls | Responsive end-to-end flows | Engineering PASS; owner review pending |
| 6 | Integration, hardening, operations, deployment | Full release checklist | BLOCKED — worker code is implemented; production supervision, alerting, backup/restore, independent review, and owner approval remain |
| 7 | Independent forward validation | Evidence review; no live unlock | Not started; not authorized |

## Final remediation stages

| Stage | Scope | Gate status |
|---|---|---|
| S0 | Reproducible verification | PASS |
| S1 | Immutable research provenance | PASS |
| S2 | Independent simulation ledger | PASS |
| S3 | Authoritative risk snapshots | PASS |
| S4 | Fenced mock execution and reconciliation | PASS |
| S5 | Secure APIs and scoped persistence | PASS — implementation commit `9f963d0`; exact-head Actions passed |
| S6 | Durable local research jobs and paper replay | PASS — implementation commit `99e667d`; exact-head Actions passed |
| S7 | Responsive research dashboard | PASS — implementation commit `51f3ab8`; exact-head Actions passed |
| S8 | Operations, evidence, and final audit | PARTIAL — development evidence passed; production operations gate remains blocked |

## Phase 0 evidence

- Scope: application scaffold, owner-authentication foundation, safe mode and
  startup defaults, environment boundaries, CI, and offline safety tests.
- Broker networking was out of scope for Phase 0; Phase 1 introduces a
  credential-gated Practice-only GET adapter. Order submission remains absent.
- `bash scripts/verify.sh`: PASS — Ruff, mypy, 32 pytest tests, 89.83% backend
  coverage, local Python dependency audit, SQLite migration upgrade/downgrade
  with schema assertions, workspace typecheck, frontend typecheck, and frontend
  production build.
- `pnpm audit --prod`: PASS — no known production Node vulnerabilities.
- Targeted Gitleaks scan of project deliverables: PASS — no leaks found.
- PostgreSQL development migration: PASS — Alembic reports
  `0001_owner_sessions (head)` and both auth tables are present. The migration
  runner commits around its PostgreSQL advisory lock so DDL persists.
- Runtime checks at the Phase 0 gate: `/api/healthz`,
  `/api/v1/system/status`, and `/api/v1/health/ready` returned HTTP 200. The
  app remained `simulation` and `paused` with order submission disabled.
- Owner authentication is intentionally unconfigured until the owner sets
  `OWNER_PASSWORD_HASH` in Replit Secrets; readiness reports this explicitly and
  login fails closed. No broker credentials were used.
- App preview was visually checked at desktop width. One upstream Starlette
  deprecation warning remains in the test client; tests pass.
- Gate result: PASS. Phase 1 then proceeded under its separate read-only scope.

## Phase 1 evidence

- Scope: fixed-host Practice GET adapter, account verification, account and
  instrument metadata, bounded bid/ask/mid candle fetches, UTC normalization,
  deterministic dataset hashes, and PostgreSQL persistence.
- Dependencies: Phase 0 passed. Official OANDA endpoint documentation was
  consulted; implementation and tests remain offline until this gate passes.
- No Practice credentials have been used and no broker request has been made.
- `bash scripts/verify.sh`: PASS — Ruff, mypy, 45 tests, 88.71% backend
  coverage, local Python dependency audit, SQLite migration upgrade/downgrade
  with all schema assertions, workspace typecheck, frontend typecheck, and
  frontend production build.
- `pnpm audit --prod`: PASS — no known production Node vulnerabilities.
- Targeted Gitleaks scan of project deliverables: PASS — no leaks found.
- PostgreSQL development migration: PASS — Alembic reports
  `0002_market_data (head)` and the candle and manifest tables are present.
- Fixture proof covers fixed Practice host, GET-only methods, account match,
  typed metadata/snapshots, bounded candles, Decimal/UTC normalization,
  deduplication, retry limits, rate limiting, redirects, and secret redaction.
- No Practice credentials were used and no broker request was made. The owner
  Practice smoke test is unrun; fixture proof satisfies this gate. Streaming
  and all broker mutations remain unimplemented.
- Runtime status confirms `simulation`, `paused`, read-only adapter implemented,
  no Practice credentials configured, and order submission disabled. Readiness
  remains closed until owner authentication is configured.
- The public landing page was checked at 402px mobile width. The signed-in
  dashboard remains unverified because owner authentication is not configured.
- Gate result: PASS. Phase 2 may start under its separate strategy/simulation/
  risk-engine scope.

## Phase 2 evidence

- Scope: pure closed-bar strategy contracts and deterministic baselines, a
  local-only next-bar simulator with explicit cost assumptions, and an
  independent conservative risk evaluator. Strategies emit signals only; risk
  decisions do not call the broker adapter.
- Dependencies: Phase 1 passed with Decimal/UTC market candles and source
  manifests. No broker credentials, outbound calls, order submission, or
  Practice execution are permitted in this phase.
- `bash scripts/verify.sh`: PASS — Ruff lint/format, mypy, 114 offline tests,
  91.38% backend statement coverage, 100% config branch coverage, 97.83% risk
  branch coverage, Python dependency audit, SQLite migration
  upgrade/downgrade, workspace/frontend typechecks, and frontend production
  build.
- `pnpm audit --prod`: PASS — no known production Node vulnerabilities.
- Targeted Gitleaks scan of backend source: PASS — no leaks found.
- Numerical tests cover long/short risk sizing; long/short fill arithmetic;
  quote conversion; bid/ask spread; commission, slippage and financing;
  gapped stops; maximum holding exits; and deterministic strategy warmup.
- Future-data isolation is enforced by passing only the trailing valid,
  completed history into strategy code. The simulator labels synthetic data,
  requires explicit cost assumptions and conversion, and never contacts a
  broker.
- Practice mode remains denied by the risk evaluator. No credentials, broker
  requests, order submissions, or Practice executions were used.
- One upstream Starlette/httpx deprecation warning remains; all checks passed.
- Gate result: PASS. Phase 3 may proceed under its separate historical
  backtesting and reporting scope.

## Phase 3 evidence

- Scope: deterministic offline historical reports, chronological
  train/validation/holdout ranges, embargo and warmup handling, expanding
  walk-forward windows, explicit cost and execution-stress scenarios,
  no-trade controls, accounting reconciliation, seeded uncertainty estimates,
  and manifest/CSV export.
- Dependencies: Phase 2 passed. No broker mutation, Practice execution,
  credential, outbound request, or live mode is used by the backtest library.
- `bash scripts/verify.sh`: PASS — Ruff lint/format, mypy, 126 offline tests,
  89.18% combined statement/branch coverage, 100% configuration branch coverage,
  97.83% risk-engine branch coverage, Python dependency audit, SQLite migration
  upgrade/downgrade, workspace/frontend typechecks, and frontend production
  build.
- Backtesting module statement coverage: accounting 94.87%, metrics 92.06%,
  splits 83.04%, runner 91.67%, exports 97.18%. Dedicated leakage, accounting,
  stress, determinism, holdout, uncertainty, and export tests pass.
- `pnpm audit --prod`: PASS — no known production Node vulnerabilities.
- Targeted Gitleaks scans of backend and tests: PASS — no leaks found.
- The original Phase 3 report exposed an explicit holdout-inspection flag and
  caller-supplied research metadata. S1 supersedes that interface: direct
  reports always seal holdout results, trusted build metadata is used when
  available, and registered trial counts come from persisted experiment state.
- Known research limitations are documented: intrabar spread attribution can
  be unknown; broker financing schedules, tick replay, liquidity, partial fills,
  explicit cash flows, a naive exposure-matched control, and multiple-testing
  correction are not implemented. Insufficient samples are marked
  inconclusive; no research threshold or strategy promotion is claimed.
- Production-plan data/research gates G1 and G2 remain INCONCLUSIVE: this
  workspace has only deterministic synthetic/offline fixtures, not two years
  of quality licensed observations or calibrated broker fee evidence. No
  strategy has been assessed for an edge or approved for Practice execution.
- One upstream Starlette/httpx deprecation warning remains; all checks passed.
- Gate result: PASS. Phase 4 may proceed under its separate Practice-only
  executor and reconciliation scope; Practice order execution must remain
  disabled until owner approval.

## Phase 4 evidence

- Scope: fixed-host Practice-only market orders; durable intents and risk
  reservations; server-side correlation; transaction replay and cursor
  reconciliation; open-order, trade, position, and protective-stop checks;
  startup recovery; owner controls and audit events.
- Dependencies: Phase 3 passed. The research evidence gates G1/G2 remain
  INCONCLUSIVE and no strategy is approved for Practice use.
- `bash scripts/verify.sh`: PASS — Ruff lint/format, mypy, 152 offline tests,
  85.36% combined statement/branch coverage, 97.22% configuration branch
  coverage, 97.87% risk-engine branch coverage, 100% lifecycle-state branch
  coverage, Python dependency audit, SQLite migration upgrade/downgrade with
  all ten schema assertions, workspace/frontend typechecks, and frontend
  production build.
- `pnpm --filter @workspace/api-spec run codegen`: PASS — generated client and
  validation schemas; workspace library typecheck passed.
- `pnpm audit --prod`: PASS — no known production Node vulnerabilities.
- `gitleaks git --pre-commit --redact --no-banner`: PASS — no leaks in the
  changed project files.
- Fault-injection coverage verifies fixed HTTPS Practice destination, a
  single non-retried POST, signed FOK orders with an adverse price bound and
  attached stop request, exact account/client correlation, unknown outcomes,
  duplicate replay prevention, concurrent executor exclusion, opaque
  transaction IDs, cursor commit only after a stable snapshot, account and
  manual-action drift, stop verification, and restart recovery without resend.
- Owner controls require session authentication and CSRF protection; arming
  also requires recent authentication and a clean fresh reconciliation.
- No broker credentials or OANDA requests were used. Practice mutation remains
  disabled by default, and passing this gate does not enable it.
- One upstream Starlette/httpx deprecation warning remains; all checks passed.
- Gate result: PASS. Phase 5 may proceed with dashboard and audit controls;
  do not enable Practice mutation.

## Phase 5 evidence (in progress)

- Scope: owner-only mobile-first Overview, Research, Activity, and Controls
  screens; persistent mode and engine status; CSRF-protected lifecycle
  controls; responsive phone navigation; explicit unavailable states rather
  than invented financial records.
- `bash scripts/verify.sh`: PASS — Ruff lint/format, mypy, 152 offline tests,
  85.36% combined statement/branch coverage, Python dependency audit, SQLite
  migration upgrade/downgrade, workspace/frontend typechecks, and frontend
  production build.
- `pnpm audit --prod`: PASS — no known production Node vulnerabilities.
- `gitleaks git --pre-commit --redact --no-banner`: PASS — no leaks in the
  changed project files. `git diff --check`: PASS.
- `pnpm --filter @workspace/oanda-forex-lab run typecheck`: PASS.
  `PORT=20044 BASE_PATH=/ pnpm --filter @workspace/oanda-forex-lab run build`:
  PASS.
- The public sign-in screen was visually checked at 390 × 844. The API
  readiness check reports `owner_auth_not_configured`; therefore private
  dashboard screens could not be signed into or visually checked in-browser.
- Account summaries, activity feeds, audit history, and bounded Practice
  history reads are now available through authenticated API routes. Durable
  research job/list/cancel, report/export access, local-paper portfolio routes,
  research-run flows, activity-filter coverage, and signed-in responsive E2E
  acceptance checks remain incomplete.
- No Practice credentials or OANDA requests were used. Practice order
  submission remains disabled.
- Gate result: NOT PASSED. Phase 6 remains blocked until the missing API
  surfaces are implemented and Phase 5 responsive end-to-end flows pass.

## Release constraints

- Nothing in this project enables real-money trading.
- The owner authorized development-only Practice setup, then chose to complete
  G1/G2 before strategy-generated orders. Development remains in `practice`,
  startup `paused`, with `BROKER_ORDER_SUBMISSION_ENABLED=false`; no order has
  been sent. Production remains untouched.
- Each later phase remains blocked until its own acceptance gate passes.

## Development Practice setup (2026-12-27)

- The owner authorized development-only Practice order capability and confirmed
  that the demo account is dedicated to this application.
- A read-only account-detail GET found no `mt4AccountID`. OANDA's account
  reference documents that field as present only for MT4-associated accounts;
  its order schema prohibits `clientExtensions` on those accounts. The selected
  non-MT4 account therefore passes the app's client-correlation compatibility
  gate. No order request was sent.
- `OWNER_PASSWORD_HASH` and `PRACTICE_ACCOUNT_HASH_KEY` were added through
  Replit Secrets. The API started successfully without displaying either value.
- The development database moved from `0002_market_data` to
  `0014_alert_delivery` through the reviewed Alembic chain. Alembic and the
  Replit development database both reported `0014_alert_delivery` at head.
  Existing application tables were empty before the upgrade; production was
  not accessed.
- Configuration precheck passed for Practice mode, explicit owner approval,
  dedicated account, client correlation, owner authentication, PostgreSQL,
  Practice credentials, and stable account identity. Startup remained paused.
- `GET /api/v1/health/ready`: HTTP 200; `ready=true`, `state=paused`,
  `brokerOrderSubmissionEnabled=false`, no readiness reasons.
- `GET /api/v1/system/status`: HTTP 200; `mode=practice`, `state=paused`,
  Practice credentials configured, order submission disabled. Research and
  paper workers report unavailable in Practice mode; readiness does not require
  the simulation-only workers for this mode.
- With the test process explicitly forced to simulation and submission off,
  `bash scripts/verify.sh` passed: 298 passed, 11 PostgreSQL integration cases
  skipped because no test PostgreSQL URL was supplied, and two deprecation
  warnings. Lint, formatting, mypy, OpenAPI contract, dependency audit,
  migrations, typechecks, and frontend build passed.
- The development order switch was turned off after the owner chose to finish
  G1/G2 first. No Practice order has been submitted and no broker POST has been
  tested. The app has no user-facing/API order-intent creation or dispatch
  route, so it has no usable order-entry flow. G3 forward validation has not
  started, and production remains disabled and undeployed.
- Configuration/evidence commit `11d14f1` was pushed to
  `audit-remediation-2026-12-25`; exact-head Actions run `52075463782` passed.

## Audit remediation roadmap stages

The roadmap in `FINAL_PRODUCTION_ROADMAP.md` is tracked separately from the
historical product phases above. Work is on `audit-remediation-2026-12-25`,
based on the fetched latest `main` revision `63e88dd30a8eeaaba513726d63a784b0a5879bda`.

| Stage | Scope | Gate status |
|---|---|---|
| S0 | Reproducible installs, verification, PostgreSQL CI service, browser harness | PASS — local checks and all Actions steps passed at `201e507192348ec7d0a537fe4bf05bb9cf82f482` |
| S1 | Immutable provenance, sealed holdout, bounded history, market calendar | PASS — `cdbd9f5eec5aaa34d94dffad9569a269dd0389a1`; Actions run 51615988701 passed |
| S2 | Independent simulation accounting, dated costs, stress, uncertainty | PASS — `4c89506af380fbf59029e3e6cdd2940f27720081`; Actions run 51623028144 passed |
| S3 | Authoritative risk and bounded read adapter | PASS — `ef7c1f56feb48bae475ef72f791baf88f80db753`; Actions run 51631012351 passed |
| S4 | Execution interlock, reconciliation, account scope, mock risk reduction | PASS — `c43e2bd1e68d194658417973fe19544c4bd97ba9`; Actions run 51701146183 passed |
| S5 | Authentication, API, and persistence remediation | PASS — exact-head Actions run 51711147217 passed |
| S6 | Local paper and durable research jobs | PASS — exact-head Actions run 51742675275 passed at `99e667d` |
| S7 | Mobile dashboard and authenticated workflows | PASS — exact-head Actions run 51961448815 passed at `51f3ab8` |
| S8 | Operations, runbooks, and handover | PARTIAL — development evidence passed; production release gate remains blocked |

### S0 evidence

- `pnpm install --frozen-lockfile`: PASS with pnpm 10.34.7.
- `bash scripts/verify.sh`: PASS — Ruff lint and format, mypy, 159 pytest
  tests, 83.84% total coverage, required risk/config/state branch thresholds,
  Python dependency audit, SQLite migration upgrade/downgrade, workspace and
  frontend typechecks, and production build.
- `pnpm audit --prod`: PASS — no known production Node vulnerabilities.
- Local disposable PostgreSQL 16 drill: PASS — upgraded from
  `0001_owner_sessions` through head and found all ten expected application
  tables.
- `pnpm --filter @workspace/oanda-forex-lab run test:e2e`: PASS — one Chromium
  public-safety smoke test. It uses synthetic API responses, blocks all
  non-local browser requests, and verifies Practice order submission displays
  disabled.
- `gitleaks git --redact --no-banner --exit-code 2`: PASS — 52 commits scanned,
  no leaks found.
- GitHub Actions run
  [51610924815](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/51610924815):
  PASS at `201e507192348ec7d0a537fe4bf05bb9cf82f482`; every workflow step
  succeeded, including PostgreSQL migration, Chromium browser smoke, both
  dependency audits, and full-history secret scan.
- The earlier main run failed only because the shallow checkout omitted the
  commit range Gitleaks tried to scan. Full-history checkout fixed that issue.
- No broker credentials, broker network requests, or broker orders were used.
- One existing Starlette/httpx deprecation warning remains in pytest output.

See [`docs/evidence/S0.md`](docs/evidence/S0.md) for the S0 scope and evidence.

### S1 evidence

- Code commit: `cdbd9f5eec5aaa34d94dffad9569a269dd0389a1`
  (`fix(data): immutable research provenance`).
- `bash scripts/verify.sh`: PASS — 174 tests, 84.35% combined statement/branch
  coverage, Ruff lint/format, mypy, Python dependency audit, SQLite migration
  upgrade/downgrade and prior-revision preservation drill, workspace/frontend
  typechecks, and frontend production build.
- Disposable PostgreSQL 16.16 migration drill: PASS — empty upgrade to
  `0004_research_provenance`, downgrade to `0003_practice_execution`, and
  legacy-data/immutability drill.
- GitHub Actions
  [51615988701](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/51615988701):
  PASS on the exact code commit. PostgreSQL migration, Chromium safety smoke,
  both dependency audits, and full-history secret scan passed; no step was
  skipped.
- S1 regressions cover holdout-suffix invariance across visible results and
  CSV exports, removal of caller-controlled holdout/trial/revision fields,
  content-addressed immutable data, honest price-component labels, UTC
  granularity alignment, cursor safety and page caps, DST/weekend/explicit
  holiday gap classification, and persisted experiment/trial lifecycle.
- No OANDA credentials, broker requests, broker orders, deployment, or main
  merge were used. Simulation remains the default; Practice submissions remain
  disabled.
- Limitations: legacy datasets remain `legacy_unassessed`; historical holiday
  closures require an explicitly supplied, versioned calendar; no holdout
  result-access API/UI or durable research job exists yet; unregistered runs
  have no authoritative trial count or multiple-testing correction. Later
  roadmap stages remain open.
- Gate result: PASS for S1's defined acceptance criteria. S2 may now begin;
  S3–S8 remain blocked until their preceding gates pass.

### S2 evidence

- Scope: roadmap findings M01–M04 and D07. S1 passed before implementation.
- Code and test commits are on `audit-remediation-2026-12-25`; exact accepted
  head: `4c89506af380fbf59029e3e6cdd2940f27720081`
  (`test(simulation): reject corrupted financing and marks`).
- `bash scripts/verify.sh`: PASS — 184 offline tests, 84.29% total statement
  and branch coverage, Ruff lint/format, mypy, Python dependency audit, SQLite
  migration upgrade/downgrade, workspace/frontend typechecks, and frontend
  production build.
- `pnpm audit --prod`: PASS — no known production Node vulnerabilities.
- `gitleaks git --redact --no-banner --exit-code 2`: PASS — 61 local commits
  scanned; no leaks found.
- GitHub Actions
  [51623028144](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/51623028144):
  PASS on the exact accepted head. PostgreSQL empty/prior-revision migrations,
  Chromium safety smoke, Python and Node dependency audits, full-history secret
  scan, and all other workflow steps passed; none were skipped.
- M01: adverse stop/gap settlement precedes insolvency termination; the
  loss-making terminal NAV, timestamp, and exposure are retained, and later
  bars are not processed.
- M02: a separate replay rebuilds cash, realized and unrealized P&L, financing,
  costs, high-water NAV, and terminal marks from signed fills, dated inputs,
  and source candles. Corrupted fills, trade summaries, financing, marks, or
  missing snapshots fail reconciliation.
- M03: executable quotes must align to instrument precision and remain
  positive; entry/exit prices and long/short stops round adversely; final
  quantities obey the instrument's order/position limits, margin and notional
  caps, and the post-cost stop-risk budget.
- M04: conversion observations require publication/effective timestamps and
  fail when missing or stale. Financing supports dated long/short quote-currency
  costs and rollover multipliers. Tests cover USD/JPY conversion and both
  financing signs; the legacy fixed per-bar value remains explicitly a
  synthetic account-currency proxy.
- D07: spread scenarios widen bid/ask around unchanged mid only within each
  evaluation window; conversion and dated financing sensitivities are explicit.
  Reports distinguish gross and net profit factors and expose a deterministic
  closed-trade block-bootstrap interval with sample count. UTC daily grouping
  documents partial first/last days and omitted missing dates.
- Limitations: S2 code verification uses offline synthetic fixtures. The
  separate G1/G2 capture below contains licensed OANDA Practice observations,
  but not account-specific historical pricing, historical financing, or a
  confirmed commission model. OHLC stop timing remains approximate; partial
  fills, liquidity, external cash flows, and actual venue costs remain
  unmodeled. No profitability or strategy edge is claimed.
- No broker credentials, outbound broker calls, orders, deployment, or main
  merge were used. Simulation remains the only enabled execution mode, and
  broker submissions remain disabled.

**S2 acceptance gate: PASS.** S3 may begin; S4–S8 remain blocked until their
preceding stage gates pass. See [`docs/evidence/S2.md`](docs/evidence/S2.md).

### S3 evidence

- Scope: M03, M05, M06, and E07 — conservative exposure sizing, strategy
  edge-cases and frozen parameters, server-only risk snapshot inputs, and
  bounded/redacted read-adapter retries.
- S2 passed before S3 began. Work remains on
  `audit-remediation-2026-12-25`.
- Exact code-and-test head:
  `ef7c1f56feb48bae475ef72f791baf88f80db753`
  (`fix(risk): persist evaluated reservation evidence`), following
  `7d3eaacb7fe5f4cacaf618dfcae3f6226a7111f0`
  (`feat(risk): authoritative snapshots`).
- `bash scripts/verify.sh`: PASS — 211 tests, 84.36% combined statement/branch
  coverage, Ruff lint/format, mypy, Python dependency audit, SQLite fresh and
  prior-revision migration upgrade/downgrade drills, workspace/frontend
  typechecks, and production frontend build. One upstream Starlette/httpx
  TestClient deprecation warning remains.
- The S3 risk path accepts a typed internal `RiskSnapshotSource`, not a caller
  `RiskContext`. It binds scope/account hashes, control generation, signal,
  frozen strategy and approved policy metadata; detects post-build context
  mutation; checks freshness and account/signal consistency; and persists
  immutable input snapshots and decision hashes with a foreign-key reference.
  Each intent also stores the evaluated risk context and the exact active
  reservations used for its cap decision.
- Regression evidence covers the $101.9999 projected daily-loss counterexample
  against a $100 cap, future signals, stale/mismatched scope, frozen strategy
  and policy approval, risk-reducing `FLAT` classification, and denial of
  sending `FLAT` through the opening transport. Strategy tests include RSI
  threshold equality, flat ATR, missing bars/lookback, future suffixes,
  short/opposite signals, no-trade behavior, and immutable parameter hashes.
- E07 tests cover conservative short notional, shared per-account read budgets,
  numeric/date `Retry-After`, non-finite and beyond-deadline backoff, bounded
  retries, and account-path/Bearer log redaction.
- `gitleaks git --redact --no-banner --log-opts='--all'`: PASS — 65 commits
  scanned. Targeted directory scans of backend, tests, migrations, and scripts
  also passed.
- GitHub Actions
  [51631012351](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/51631012351):
  PASS for the exact S3 code-and-test head; both code package commits passed CI.
- S3 uses deterministic mock snapshots only. A reconciled live broker/ledger
  snapshot producer is not connected, and production broker submission remains
  disabled; do not treat the mock source as real-account authority.
- No broker credentials, outbound broker calls, broker orders, deployment, or
  merge into `main` were used. No profitability or strategy-edge claim is made.

**S3 acceptance gate: PASS for the mock-only scope.** S4 may begin. The
unconnected production snapshot producer remains a hard restriction on any
Practice submission. See [`docs/evidence/S3.md`](docs/evidence/S3.md).

### S4 evidence

- Scope: WP4 execution interlock and reconciliation — E01–E06; E07's bounded
  read-only behavior remains covered by the passing S3 tests.
- S3 passed before S4 began. All work remains on
  `audit-remediation-2026-12-25`; no merge or deployment occurred.
- Exact accepted head: `c43e2bd1e68d194658417973fe19544c4bd97ba9`
  (`fix(execution): enforce mode and account scoping on reads`). The S4 package
  includes `15920913ab4a92c1e0c99febeff61357664bac80`,
  `02044136381a166a5121097b0ac29488181f515e`, and
  `bc424a6b92f517d6c1c013abd34657b32eb86750`.
- `bash scripts/verify.sh`: PASS — 244 tests passed, 3 PostgreSQL-only tests
  skipped locally because `TEST_POSTGRES_URL` is configured in CI, 84.15%
  combined statement/branch coverage, Ruff lint/format, mypy, Python dependency
  audit, SQLite fresh/prior-revision migration drills through `0009`, workspace
  and frontend typechecks, and frontend production build. One existing
  Starlette/httpx TestClient deprecation warning remains.
- `pnpm --filter @workspace/api-spec run codegen`: PASS after the risk-reduction
  endpoints and schemas were added to the OpenAPI source.
- Local `gitleaks git --redact --no-banner --exit-code 2`: PASS — 71 commits
  scanned with no leaks. The exact-head Actions secret scan also passed.
- GitHub Actions
  [51701146183](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/51701146183):
  PASS at the exact accepted head. All 31 recorded steps succeeded, including
  PostgreSQL process tests, PostgreSQL empty/prior-revision migration drills,
  Chromium safety smoke test, dependency audits, and secret scan; none were
  skipped.
- E01/E02 tests cover process-level PostgreSQL admission fencing, durable
  generation/latch behavior, startup recovery without replay, lock loss, and
  fault persistence. E04/E05 tests cover correlated acknowledgements,
  transaction attribution, cursor/checkpoint atomicity, account financial
  reconciliation, protection-stop linkage, and fail-closed discrepancies.
- E06 uses a stable account HMAC key independent of session signing, preserves
  and pauses the ambiguous legacy control cursor, scopes reads and recovery by
  Practice mode and account, and pauses older scopes on an account switch.
  Foreign-account activity/audit rows are not returned to the active scope;
  execution queries use explicit Practice-mode/account predicates.
- E03 provides a scoped, expiring and idempotent preview/confirmation protocol.
  Confirm requires recent authentication and an injected test-only transport;
  the production app has no such transport configured. Partial/unknown results
  fault the engine and are not retried.
- No broker credentials were read or used, no OANDA requests or orders were
  made, and order submission remains disabled. Tests use synthetic account
  identifiers and injected fake transports only.
- Intermediate GitHub Actions run
  [51699493210](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/51699493210)
  failed at its secret-scan step; subsequent exact-head runs 51699698654,
  51700573827, and 51701146183 passed, with the final run verifying the current
  head and reporting no skipped steps.

**S4 acceptance gate: PASS for the mock-only scope.** S5 may begin. The app
still has no connected authoritative production risk snapshot producer; broker
submission and live trading remain unavailable. See
[`docs/evidence/S4.md`](docs/evidence/S4.md).

### S5 evidence (passed)

- Scope: authentication and request-boundary hardening; typed API surface;
  owner/account-scoped persistence reads; local-only research and paper
  persistence foundation. S4 passed before S5 began.
- Local implementation now adds owner-authenticated, bounded dataset,
  strategy-version, risk-policy, order, fill, trade, position, risk-decision,
  and reconciliation reads. Fill and decision responses omit raw broker and
  risk-context payloads. No new migration was required; migration `0010` was
  already added in the preceding persistence work package.
- Activity, audit, dataset, strategy, risk-policy, and Practice history pages
  use signed, scope/filter-bound keyset cursors with stable timestamp/ID order.
  The Activity screen uses cursor-based previous/next navigation.
- The API contract includes owner-authenticated research job/report/export and
  local-paper portfolio routes. Those 13 routes return a sanitized HTTP 503
  until S6 supplies their workers; they do not fabricate progress or financial
  records, and no broker transport is used.
- OpenAPI and generated TypeScript/Zod clients describe 42 FastAPI operations.
  The route check compares paths, methods, parameter names/requiredness/bounds,
  body refs, and success response refs.
- `bash scripts/verify.sh`: PASS locally — 252 tests passed, 5 PostgreSQL-only
  tests skipped because `TEST_POSTGRES_URL` is provided by CI, 84.47% total
  coverage, Ruff, mypy, Python dependency audit, SQLite fresh/prior-revision
  migration upgrade/downgrade checks, workspace typechecks, and frontend build.
  Two upstream TestClient deprecation warnings remain.
- `pnpm --filter @workspace/oanda-forex-lab run test:e2e`: PASS — 3 Chromium
  tests cover fail-closed public state, clearing failed login passwords, and
  preventing previous-session cache leakage after logout/re-login.
- `pnpm --filter @workspace/api-spec run codegen`: PASS.
  `uv run --locked python -m scripts.check_openapi_contract`: PASS — 42
  operations and query/path constraints match.
- The API workflow restarted successfully and `/api/healthz` returned HTTP 200.
- Implementation commit `9f963d0e8e37490e3ed9d6f1877331701552b271` is pushed to
  `audit-remediation-2026-12-25`. GitHub Actions run
  [51711147217](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/51711147217)
  passed on that exact SHA. CI passed offline/PostgreSQL tests, empty and
  prior-revision migration drills, PostgreSQL backup/restore, Ruff, mypy,
  FastAPI/OpenAPI contract validation, frontend typechecks/build, and public
  safety browser smoke.
- S5 audit scope: A01–A03, F05, F06, and F08. The persistence head is migration
  `0010_research_paper_persistence`.
- Research and local-paper workflows remain unavailable by design until S6;
  the typed routes currently return explicit 503 responses. S6 must replace
  those states with persisted worker behavior. The signed-in Activity page was
  not visually verified because the preview browser has no owner session.
- No broker credentials or requests were used. The API still defaults to
  simulation, Practice submission remains disabled, and no broker orders,
  deployment, or main merge occurred.

**S5 acceptance gate: PASS.** Stage evidence is tracked in
[`docs/evidence/S5.md`](docs/evidence/S5.md). S6 may begin; S7 and S8 remain
blocked by their dependencies.

### S6 evidence (passed)

- Scope: durable owner-scoped research jobs, immutable report/export access with
  sealed holdout, resumable local paper replay, persisted risk decisions,
  position/equity evidence, bounded activity and lifecycle audit reads.
- Dependency: S5 acceptance gate passed at implementation SHA
  `9f963d0e8e37490e3ed9d6f1877331701552b271`; exact-head Actions run
  `51711147217` passed before S6 began.
- `bash scripts/verify.sh`: PASS locally — 260 tests passed, 6 PostgreSQL-only
  tests skipped because `TEST_POSTGRES_URL` is configured in CI, 84.07% total
  statement/branch coverage, Ruff lint/format, mypy, Python dependency audit,
  SQLite fresh/prior-revision migration upgrade/downgrade, workspace typecheck,
  and frontend production build.
- `pnpm --filter @workspace/api-spec run codegen`: PASS.
  `uv run --locked python -m scripts.check_openapi_contract`: PASS — all 44
  FastAPI operations match the typed OpenAPI contract.
- Research API integration tests cover idempotent enqueue, conflicting
  idempotency keys, per-owner active-job limit, worker completion, sealed
  report/export, freeze/release without unsealing, and paper replay.
- Paper tests cover deterministic events, persisted cursor replay after
  pause/restart, startup recovery to paused state, explicit unavailable marks,
  source labels, audit trail, risk decisions, synthetic fees/fills, and zero
  Practice order intents.
- Migration `0011` preserves SQLite immutable trial guards across table rebuilds;
  migrations `0012` and `0013` bind replays to immutable reports and add
  owner-scoped append-only lifecycle audit records. Upgrade and downgrade
  drills passed.
- PostgreSQL concurrency coverage verifies owner active-job serialization and
  distinct worker claims.
- GitHub Actions run
  [51742675275](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/51742675275)
  passed on exact implementation head
  `99e667da84857f43d881149411439a0aaaa50d6d`. Hosted PostgreSQL tests and
  migration drills, PostgreSQL backup/restore, browser smoke, dependency audits,
  secret scan, and all other workflow steps passed.
- No broker credentials were accessed or used, no OANDA request was made, no
  broker order was submitted, and Practice submission remains disabled.

**S6 acceptance gate: PASS.** S7 may begin; S8 remains blocked on S7. See
[`docs/evidence/S6.md`](docs/evidence/S6.md) for detailed S6 evidence.

### S7 evidence (passed)

- Scope: responsive Overview, Research, Activity, and Controls screens; truthful
  unavailable values; persisted job/report identifiers; bounded activity reads;
  authenticated controls; session-expiry cleanup; and mock-only flatten review.
- Dependency: S6 passed on implementation SHA
  `99e667da84857f43d881149411439a0aaaa50d6d` with exact-head Actions run
  `51742675275`.
- `bash scripts/verify.sh`: PASS — 261 passed, 6 PostgreSQL-only tests skipped
  locally, 84.40% total coverage; Ruff lint/format, mypy, Python dependency
  audit, SQLite fresh/prior-revision migration drills, workspace typecheck,
  OpenAPI contract check (44 operations), and frontend production build passed.
- `pnpm --filter @workspace/oanda-forex-lab run test:e2e`: PASS — 12 Chromium
  tests covering 320×568, 390×844, 430×932 and 1280×800; light/dark styles,
  150% text scaling, keyboard skip/focus and named controls, route history,
  no horizontal overflow, unknown/503/offline controls, session expiry,
  login/logout cache clearing, research job/report/holdout/export controls,
  activity paging/filters, pause/e-stop, denied reset, and mock flatten expiry
  and duplicate-click behavior.
- `pnpm --filter @workspace/oanda-forex-lab run test:e2e:fullstack`: PASS —
  authenticated browser flow through the same-origin Vite proxy to FastAPI and
  a fresh migrated SQLite database; four screens, server pause/e-stop, persisted
  fault after reload, disabled reset, and no broker requests.
- Exact implementation head:
  `51f3ab8bf324de1d66043fafd92230dd7d4b92c3` on
  `audit-remediation-2026-12-25`. GitHub Actions
  [51961448815](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/51961448815)
  passed on that SHA: all 35 workflow steps succeeded, including PostgreSQL
  concurrency/migration and backup/restore checks, browser tests, both
  dependency audits, and the full-history secret scan.
- Gitleaks initially identified one synthetic idempotency-key string in an old
  test revision. A single fingerprint-specific `.gitleaksignore` entry records
  that false positive; the local full-history scan and hosted secret scan pass.
- F01–F04: absent account P&L, risk budgets, or hard-limit fields remain
  explicitly unknown; research actions use persisted IDs and keep reports
  sealed; activity is paginated and source-labeled; pause/e-stop and mock-only
  flatten remain distinct. Arming is unavailable in the UI; fault reset remains
  blocked until fresh clean reconciliation.
- F05–F08: logout and 401 expiry clear private query state; expired sessions
  return to sign-in; password fields clear after failed login; responsive and
  accessible control-name checks pass; authenticated screens use the same-origin
  FastAPI service and generated OpenAPI client.
- Limitations: activity time/strategy/text filters apply to the currently loaded
  page; API contracts do not expose actual account P&L or risk-budget totals, so
  the UI reports unknown; no physical screen-reader device test or live broker
  verification was performed. The Replit preview has no owner password or
  production database configured, so its readiness endpoint correctly returns
  503 and its visitor screenshot shows the public sign-in page; authenticated
  flows were tested with a synthetic owner session.
- No OANDA credentials or broker requests were used; order submission remained
  disabled. No deploy or main merge occurred. Broader market-evidence gates
  remain inconclusive and are not implied by the UI pass.

**S7 acceptance gate: PASS.** S8 may begin. See
[`docs/evidence/S7.md`](docs/evidence/S7.md) for the stage evidence.

### S8 evidence and release decision

- Scope: operational topology recommendation, fail-closed recovery and
  secret-handling runbooks, an open-paper-position PostgreSQL backup/restore
  fixture, and final audit evidence. No deployment or live broker behavior.
- `bash scripts/verify.sh`: PASS locally — 261 passed, 6 PostgreSQL-only tests
  skipped, 84.40% coverage; Ruff, mypy (including the new recovery fixture),
  Python dependency audit, SQLite migration drills, typechecks, and build
  passed. Two upstream Starlette/httpx deprecation warnings and the existing
  516.98 KB frontend bundle warning remain.
- `pnpm --filter @workspace/oanda-forex-lab run test:e2e`: PASS — 12 tests.
  `pnpm --filter @workspace/oanda-forex-lab run test:e2e:fullstack`: PASS — 1
  authenticated test. Both were rerun after the dependency update and before
  the docs-only runbook changes.
- At the accepted S8 head, Replit dependency audit, SAST, and HoundDog reported
  0 findings; the Node production audit reported no known vulnerabilities.
  Those Replit scans were not rerun for the worker follow-up. The follow-up
  changes no package dependencies. Exact-head CI reran Python and Node dependency
  audits plus the secret scan on the worker-safety commit; all passed.
- Exact implementation SHA
  `90407e739f2bec61bbae8b5da22c5b5685a158f0` passed GitHub Actions
  [51963987685](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/51963987685):
  all 35 steps succeeded with no skips. This includes PostgreSQL migration and
  backup/restore with a synthetic open paper lot, both browser suites, both
  dependency audits, and the secret scan.
- Local Gitleaks scanned 134 committed revisions with no leaks at the accepted
  S8 head. The historical synthetic idempotency fixture has one exact
  fingerprint allowlist entry; the hosted secret scan also passed on the final
  worker-safety commit.
- Production topology, external alert delivery, production backup/restore,
  G0–G4 independent review, and deployment remain unverified or unauthorized.
  See [`docs/OPERATIONS_RUNBOOK.md`](docs/OPERATIONS_RUNBOOK.md).

**S8 development evidence: PASS. Production operations/release gate: BLOCKED.**
The separate simulation worker and worker-aware API status are implemented, but
the worker and alert monitor are not deployed under production supervisors, live
Resend delivery remains disabled and unverified, and no deployment or independent owner
review was authorized. See
[`docs/evidence/S8.md`](docs/evidence/S8.md) and
[`FINAL_ACCEPTANCE.md`](FINAL_ACCEPTANCE.md) for the finding-by-finding result.

### Supervised simulation worker follow-up

- Scope: give research and local-paper jobs a separately runnable,
  simulation-only process, fail API readiness closed when the worker is absent,
  and prevent duplicate active workers. This does not authorize deployment.
- Dependency: S0–S8 code and the existing PostgreSQL research/paper schema.
  No database migration was needed; PostgreSQL session-level advisory locks
  release automatically when the worker's dedicated connection closes.
- `bash scripts/verify.sh`: **PASS** — 270 passed, 10 PostgreSQL-only tests
  skipped locally, 84.77% total coverage. Ruff, mypy, Python dependency audit,
  SQLite migration drills, OpenAPI contract, workspace/frontend typechecks, and
  production build passed.
- `pnpm --filter @workspace/oanda-forex-lab run test:e2e`: **PASS** — 12
  Chromium tests. `pnpm --filter @workspace/oanda-forex-lab run
  test:e2e:fullstack`: **PASS** — 1 authenticated FastAPI browser test.
- `uv run --locked python -m scripts.check_openapi_contract`: **PASS** — all 44
  FastAPI operations match the typed OpenAPI contract. Generated TypeScript and
  Zod clients include worker readiness fields.
- Five PostgreSQL-only worker tests cover duplicate locking/recovery, API status
  against the shared process lock, graceful child shutdown, child-thread loss,
  and abrupt process termination. They require `TEST_POSTGRES_URL` and run in
  hosted CI.
- Implementation commit `7e5e333230a65150d76d52c6478d9ce49c05c0d8` passed
  exact-head GitHub Actions run
  [52034597021](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52034597021):
  all 35 steps passed with no skips, including hosted PostgreSQL worker tests.
- Test commit `af7e145b8be2c8c4a7112b048e38ad02b7cb492d` passed exact-head
  GitHub Actions run
  [52035122916](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52035122916):
  all 35 steps passed with no skips, including hosted PostgreSQL worker tests.
- Final worker-safety commit `9ba4c1fa565e083b48b204db26df34168b39ffcf` passed
  exact-head GitHub Actions run
  [52035673227](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52035673227):
  all 35 steps passed with no skips. This run includes hosted PostgreSQL worker
  tests, browser suites, dependency audits, and the secret scan.
- Production API role does not start worker threads. The `python -m
  backend.worker_main` entry point refuses non-PostgreSQL, incomplete-schema,
  non-simulation, or submission-enabled configurations. Research and paper
  endpoints remain unavailable until the worker lock is held. The worker CLI
  reads only the database URL and safety settings, not owner, session, or OANDA
  secrets.
- The production build still emits a 517.30 KB JavaScript chunk warning;
  pytest reports two upstream Starlette/httpx deprecation warnings.
- No OANDA requests or orders, Practice submission, deployment, or `main` merge
  occurred.

### Safety-alert delivery follow-up

- Scope: make simulation-worker outages and recovery visible through a durable,
  disabled-by-default Resend outbox, independent monitor, safe API status, and
  authenticated overview. This does not start a production monitor or send email.
- `bash scripts/verify.sh`: **PASS** — 289 passed, 10 PostgreSQL-only tests
  skipped locally, 84.86% total coverage. Ruff, mypy, dependency audit, SQLite
  migration upgrade/downgrade, OpenAPI, workspace/frontend typechecks, and
  production build passed.
- `pnpm --filter @workspace/oanda-forex-lab run test:e2e`: **PASS** — 12
  Chromium tests. `pnpm --filter @workspace/oanda-forex-lab run
  test:e2e:fullstack`: **PASS** — 1 authenticated FastAPI browser test,
  including alert health fields.
- Offline tests cover Resend success, timeout/rejection, fixed host and no
  redirects, idempotency, bounded retries and crash recovery, worker transition
  deduplication/recovery, status redaction, disabled safety gates, and CLI test
  behavior without provider calls.
- Alert migration `0014_alert_delivery` upgraded and downgraded successfully in
  SQLite and in hosted PostgreSQL CI. The first CI run exposed an outdated
  backup/restore revision assertion; after changing its expected version to
  `0014_alert_delivery`, exact-head Actions run
  [52040656688](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52040656688)
  passed. The later evidence-documentation commit also passed exact-head run
  [52041186248](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52041186248).
- No Replit Resend integration connection was added. The three required secret
  keys are present, but values were not read and provider delivery is unverified.
  `ALERTS_ENABLED` remains false; no real email or Resend request was made.
- Details: [`docs/evidence/alert-delivery.md`](docs/evidence/alert-delivery.md).

### Queued simulation progress follow-up

- Scope: separate research-worker process availability from persisted research
  queue progress in the system-status API and authenticated overview. Queue
  states are unknown, idle, queued, progressing, and stale. No schema migration
  was needed.
- A running job is stale when its heartbeat is older than 60 seconds or its
  lease has expired. A queued job becomes stale 60 seconds after its latest
  state update; this keeps recently requeued work from being mislabeled.
- `bash scripts/verify.sh`: **PASS** — 298 passed, 10 PostgreSQL-only tests
  skipped locally, 0 failed; 84.88% total coverage. Ruff, mypy, Python
  dependency audit, SQLite migration drills, 44-operation OpenAPI contract,
  workspace/frontend typechecks, and production build passed.
- `pnpm --filter @workspace/oanda-forex-lab run test:e2e`: **PASS** — 12
  Chromium tests. `pnpm --filter @workspace/oanda-forex-lab run
  test:e2e:fullstack`: **PASS** — 1 authenticated FastAPI browser test,
  including worker-versus-queue display.
- Implementation commit `ce1fedcd6dd9d0a1b33ca8118dcf215a77b090d4` passed
  exact-head GitHub Actions run
  [52065266189](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52065266189),
  including hosted PostgreSQL checks, both browser suites, audits, and secret
  scanning.
- Test-refinement commit `ed127fb272335a17d258853be83d9c4e9d6be3da` passed
  exact-head Actions run
  [52066163909](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52066163909).
  The status-documentation commit `55eb7e7abbeb646b54704914ed16964c89284b41`
  also passed run
  [52065760588](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52065760588).
- Unit cases cover recent and stale running heartbeats, a fresh queued job, a
  requeued job, an old unclaimed job, an empty queue, unavailable database, and
  the separate process/queue fields in API status. Stale heartbeat and expired
  lease are tested independently.
- The running preview status endpoint reports queue `unknown` because the
  development preview has no database; worker availability is false and broker
  submission is false. This is the intended fail-closed response.
- No OANDA request, broker order, email, deployment, production database
  access, or `main` merge occurred.

### Abrupt worker process recovery follow-up

- Scope: verify the PostgreSQL session advisory lock across real process
  boundaries using a synthetic queued job, with no broker code or network calls.
- The subprocess test confirms a live worker holds the lock, a second process is
  rejected, SIGKILL releases the lock, and a replacement starts without
  executing the already completed synthetic job again.
- The probe uses a unique PostgreSQL schema and test-only database URL. Its
  environment removes broker, owner, session, and alert credentials and forces
  simulation mode, paused startup, and disabled broker submissions.
- `uv run --locked pytest tests/test_worker_supervisor.py -q`: **PASS** — 9
  passed, 5 PostgreSQL-only cases skipped locally because `TEST_POSTGRES_URL`
  is not configured. Ruff, formatting, and Python compilation passed.
- `bash scripts/verify.sh`: **PASS** — 298 passed, 11 PostgreSQL-only tests
  skipped locally, 84.88% total coverage. The new subprocess case was skipped
  locally and ran in hosted PostgreSQL CI.
- Final test commit `8ad59728474f43b0a157f1d012c25ffdde763527` passed exact-head
  GitHub Actions run
  [52069127104](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52069127104):
  all checks passed, 309 Python tests passed with no skips, both browser suites
  passed (12 and 1 tests), and migration, restore, dependency-audit, and secret
  scan steps passed.
- The hosted recovery test used only a synthetic database row. No OANDA request,
  broker order, email, deployment, production database access, or `main` merge
  occurred.

### Read-only Practice account connectivity check

- After the user supplied credentials through Replit Secrets, a one-off test
  instantiated the existing fixed-host `PracticeReadOnlyClient` in isolated
  test mode with startup paused and broker submissions disabled.
- The OANDA Practice account-list and instrument endpoints returned the
  configured account and the three initial research instruments. A separate
  historical-candle read returned the authorized H1 research data described
  below. No account identifier, balance, or raw candle values were committed.
  These were GET-only requests; no persistent execution setting changed.
- The first supplied account identifier failed local format validation before
  any network request. The corrected value was entered through the secure
  Secrets flow; the read-only check then passed.
- No order, mutation, email, production database access, deployment, or `main`
  merge occurred. The process read credentials only from Replit Secrets and did
  not read the chat message. Rotate the chat-exposed token if it matches the
  stored secret.
- Details: [`docs/evidence/practice-account-connectivity.md`](docs/evidence/practice-account-connectivity.md).

### G1/G2 market-data capture (2026-12-27)

- The owner selected OANDA Practice historical candles, `AUD_USD` H1, and asked
  for two additional high-turnover pairs. `EUR_USD` and `USD_JPY` were selected
  using the BIS April 2025 global OTC turnover table; they also match the
  production plan's initial research universe. This is a global ranking, not an
  OANDA-account volume claim.
- The existing GET-only Practice adapter retrieved completed H1 MBA history
  for all three pairs. Private development manifests pass candle-integrity and
  gap-classification checks. The earlier manifests with the initial weekly-only
  calendar remain immutable; revised manifests apply the documented holiday
  closures without filling or altering missing bars. Counts, date coverage, and
  dataset hashes remain in private development storage, not this public repo.
  Each latest manifest clears the production plan's two-year minimum coverage
  threshold.
- This passes the initial data-coverage and candle-integrity checks only.
  OANDA documents that historical candles may use a base price group and differ
  from account-specific live pricing. The owner selected raw-spread-plus-
  commission pricing, but the exact account fee schedule is unverified. The
  public OANDA Australia financing table exposes a rolling year of generic
  historical rates; it is not account-specific and does not cover the full
  research history. Account-specific spread evidence, historical financing
  beyond the public window, slippage evidence, independent ledger
  recomputation, and the frozen-cost research run remain outstanding.
- G1 and G2 remain **INCONCLUSIVE**. No strategy is approved for Practice,
  broker submission remains disabled, and no order was sent. See
  [`docs/evidence/g1-g2-market-data.md`](docs/evidence/g1-g2-market-data.md).
- The latest cost-ledger diagnostic code commit `55419c6496bc47b3e17208fcef1aa57b27777c3f`
  passed exact-head GitHub Actions run
  [52097271239](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52097271239).

### G1 bounded cost and ledger diagnostic

- The account currency was read through an OANDA Practice account-summary GET;
  the account identifier and monetary balances were not retained in the report.
- The official OANDA Australia February 2026 raw-fee sheet lists a standard
  commission for the selected model. The diagnostic applies that standard
  schedule provisionally; it does not verify the account's legal entity or fee
  tier. Premium fees may be lower.
- `uv run --project . --locked python -m scripts.g1_cost_ledger_audit`: PASS
  on the three private Practice datasets. The bounded intraday round-trip
  checks applied commission and one-tick slippage, derived quote-to-account
  conversions only from previously completed H1 candles, used 2x conversion
  stress, and passed the independent ledger replay. They deliberately excluded
  rollover financing and produced no strategy performance evidence.
- A real-data diagnostic exposed Decimal cancellation in the simulator's
  unrealized-P&L snapshot and a multiplication-order mismatch in spread
  attribution. The simulator now records source-derived unrealized P&L directly
  and calculates spread cost in the same operation order as the independent
  ledger. A synthetic high-balance precision regression covers the failure.
- `bash scripts/verify.sh`: PASS — 304 tests passed, 11 PostgreSQL-only tests
  skipped locally, and two deprecation warnings. Lint, formatting, mypy,
  dependency checks, migration drills, OpenAPI contract, frontend typechecks,
  and production build passed.
- G1 remains **INCONCLUSIVE**. The provisional fee and one-tick slippage are not
  account-calibrated; financing was excluded from this diagnostic, and the
  public funding table covers less than the full research period.

### G2 exploratory sensitivity (2026-12-27)

- A fixed-strategy sensitivity run completed as an exploratory diagnostic, not
  as an acceptance result. Per-instrument derived outcomes remain private and
  are not reproduced in this public repository pending license confirmation.
- Holdout remained sealed, account-specific pricing was not verified, financing
  was not included, and broker order submission remained disabled.
- G1 and G2 remain **INCONCLUSIVE**. This run does not approve any strategy for
  Practice execution.

### G2 exploratory runner performance follow-up (2026-12-28)

- The direct exploratory runner previously spent over 20 minutes rebuilding and
  hashing a validated `CandleBatch` for each strategy decision bar. It now passes
  strategies an immutable as-of history view over the same validated candles,
  without exposing a full dataset hash or recomputing one per bar.
- Regression coverage verifies the view contains only the requested trailing
  candles and cannot rebuild the hashed dataset batch. `bash scripts/verify.sh`:
  **PASS** — 313 passed, 12 PostgreSQL-only skipped, 84.82% total coverage;
  Ruff, formatting, mypy, OpenAPI, migrations, workspace typechecks, and build
  passed.
- Exact-head commit `9b1cdf1a7b04f783092346e822e984a6d631bc53` passed GitHub
  Actions run
  [52212947455](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52212947455):
  all 35 steps succeeded.
- Additional fixed-strategy exploratory diagnostics completed on privately
  stored historical data. Holdouts stayed sealed and the gates remained
  inconclusive. Per-instrument derived outcomes are not included in this public
  repository pending confirmation of the applicable market-data license.
- These direct runs do not persist reports or register experiment trials.
  Authoritative trial counts and multiple-testing correction remain unavailable;
  they cannot satisfy G2 or authorize Practice.
- G1 and G2 remain **INCONCLUSIVE**. No strategy is approved and no Practice
  order was sent.

### Practice order-path gate hardening (2026-12-28)

- Added an account-scoped, fixed-host HTTPS GET for current OANDA Practice
  prices. Mocked tests validate requested-instrument coverage, duplicate rows,
  and home-conversion parsing; no broker request was made during validation.
- Authoritative risk snapshots now default G1/G2 to false and require a
  SHA-256 evidence reference for either passed gate. The risk engine rejects
  Practice contexts missing either gate. The Practice executor persists a
  blocked intent before it reaches submission configuration or the order
  transport.
- Added an owner-authenticated, recent-session/CSRF-protected strategy-order
  preflight endpoint. It checks that the selected strategy and risk policy are
  approved and owner-scoped, then returns blockers without accepting units,
  prices, or direction. The endpoint explicitly creates no intent and cannot
  dispatch.
- Offline regression tests confirm that failing either gate, or both, never
  calls the order transport. Focused risk/execution tests passed: 100 passed.
- `bash scripts/verify.sh`: **PASS** — 320 passed, 12 PostgreSQL-only skipped,
  84.94% coverage; Ruff, formatting, mypy, OpenAPI consistency (47 operations), migrations,
  workspace typechecks, and frontend build passed. The frontend build emitted
  its existing large-chunk advisory.
- The requested strategy-order creation/dispatch path remains **incomplete**.
  The new endpoint is preflight only; there is still no trusted production
  provider for G1/G2 evidence, authoritative risk snapshots, or live strategy
  signals, and no order-dispatch route. G1/G2 remain inconclusive; no strategy
  is approved and no order has been submitted. Do not enable Practice
  submissions.

### One-time owner setup (2026-12-27)

- Added a server-side, token-gated one-time owner setup flow. The API generates
  an Argon2id hash, stores it in the singleton owner credential row, closes
  setup after the first claim, revokes any earlier owner sessions, and
  authenticates the new owner.
- A configured `OWNER_SETUP_TOKEN` must contain at least 32 characters and is
  compared in constant time. The token and password are never persisted or
  returned. Existing `OWNER_PASSWORD_HASH` remains a login fallback until the
  database credential exists.
- The sign-in screen shows the setup form only when the API reports that the
  token is configured and no owner credential exists. No open signup or
  password-recovery endpoint was added.
- `bash scripts/verify.sh`: PASS — Ruff, formatting, mypy, OpenAPI contract,
  312 tests passed with 12 PostgreSQL-only tests skipped locally, 84.80%
  combined coverage, dependency audit, migration upgrade/downgrade,
  typechecks, and production build.
- `pnpm --filter @workspace/oanda-forex-lab run test:e2e`: PASS — 13 browser
  tests, including setup-form behavior. `pnpm --filter
  @workspace/oanda-forex-lab run test:e2e:fullstack`: PASS — one full-stack
  browser flow; the complete Alembic chain, including `0015_owner_credentials`,
  upgraded a temporary SQLite database.
- `OWNER_SETUP_TOKEN` remains in Replit Secrets at the owner's request. Before
  the first claim, the restarted API reported `setupAvailable=true`; readiness
  was HTTP 200, the engine was paused, and broker order submission was disabled.
  On 2026-12-28 the owner confirmed that one-time setup and sign-in succeeded.
  The password and token were not accessed, and the post-claim setup status was
  not independently queried. The database credential row prevents another
  setup claim even while the bootstrap token remains configured.
- Actions run `52105351962` exposed a backup/restore check still pinned to
  Alembic revision `0014_alert_delivery`; run `52107128086` then found a
  PostgreSQL-specific formatting difference in the check-constraint text. The
  migration test now verifies the named constraint by rejecting an invalid
  owner key. Run `52108822562` exposed that the concurrent-claim test treated
  an Argon2 mismatch as an unhandled exception; its verifier now treats a
  mismatch as a failed candidate.
- Exact code-and-test HEAD
  `e0cfcb281cb0071c74c1cfb494a72a2c533d22f0` passed GitHub Actions
  [run 52109079207](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52109079207):
  all 35 steps succeeded with no skips. Pytest reported 324 passed, 0 failed,
  and 85.15% total coverage. PostgreSQL owner-claim concurrency, empty/prior
  revision migrations, backup/restore, both browser suites, dependency audits,
  and the full-history secret scan passed; no known vulnerabilities or leaks
  were reported.
- Acceptance-evidence commit
  `0c7c1661dd208a221414e8868f6a69f7aac1b4b9` also passed all 35 steps in
  Actions run
  [52109879712](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52109879712).
- No deployment, merge, live trading, or broker order occurred.

### G1/G2 registered precision-corrected rerun (2026-12-28)

- The replacement cohort was preregistered before its results were inspected.
  All nine records retained the original candidate universe, H1 datasets,
  strategy parameters, cost assumptions, and analysis windows. Their
  implementation and dependency-lock hashes matched the corrected source and
  `uv.lock`; the optional trusted revision field is null in this runtime and
  that provenance limitation is documented in the preregistration.
- All nine replacement trials and owner-scoped reports completed successfully.
  Each replacement experiment is frozen with one completed trial. Every visible
  strategy and no-trade ledger replay passed. All reports retain sealed
  holdouts; no holdout was released or inspected.
- The original cohort remains intact: four successful reports and one failed
  attempt are preserved, and its four unstarted records remain unrun. Across
  both cohorts, 14 trials were attempted and 13 reports were persisted.
- Quantitative results remain in owner-scoped research reports and are not
  reproduced in this public repository pending market-data license
  confirmation. G1/G2 remain **INCONCLUSIVE**: account-specific fee and
  financing evidence is still absent, and the documented G2 gate is not met.
  The strategy-order preflight remains blocked; broker submission is disabled.
- `bash scripts/verify.sh`: **PASS** — 321 passed, 12 PostgreSQL-only tests
  skipped locally, and 84.99% coverage. Ruff, formatting, mypy, OpenAPI,
  migration drills, workspace typechecks, and production build passed.
- Corrected accounting commit
  `7d54f17876410de0cf0ed124d6085919b6dd3147` passed exact-head GitHub Actions
  run [52231242949](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52231242949).
  The preregistration amendment commit
  `3bb1eb29132391a30d863de4cf1fd5ce8ffd24a2` passed
  [run 52231923126](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52231923126).
  Later provenance and report-redaction commits changed documentation only;
  they did not trigger a workflow.
- Final research-status and acceptance documentation commit
  `23a7689f14f2af06999d155b8374bbdfae00f5dc` passed exact-head Actions run
  [52250655659](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52250655659).
- No broker request or order, production database access, deployment, or merge
  to `main` occurred. Current public reports omit per-instrument outcomes;
  earlier branch history was not rewritten.

