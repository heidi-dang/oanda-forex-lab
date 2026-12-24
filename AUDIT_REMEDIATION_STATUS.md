# Audit remediation status — 2026-12-25

Original audit baseline: `c5b8cf1d46845dca755ab52c2cc5956c9d1f79a1`. The remediation branch now includes fetched `main` at `63e88dd30a8eeaaba513726d63a784b0a5879bda` and addresses findings in roadmap order. It still covers a **subset** of the 33 findings in the independent `AUDIT.md` and `PHASE5_FIX_PLAN.md`. **This document is not a release certificate.**

## Committed and checked
- CI installs pnpm before setup-node caching. The previous source baseline CI failed before any tests executed.
- Walk-forward evaluations exclude the sealed chronological holdout.
- Risk engine rejects future/stale signals, and deducts existing reserved stop risk from remaining daily and high-water loss headroom.
- Simulator processes the terminal insolvency bar and records a loss-making equity snapshot after adverse stops rather than truncating it before the stop execution.
- Accounting independently reconstructs signed fill P&L, matches all fills and terminal mark, checks cash and NAV against the equity curve.
- Data schemas validate finite OHLC, crossed bid/ask opens/closes and canonical candle-batch fingerprints. Backtest requires complete MBA bars.
- Validation errors omit sensitive submitted request content.
- Execution startup/pause preserve fault latches, explicit recent-auth/CSRF fault-reset requires fresh reconciliation and no unresolved orders; acknowledgement direction/instrument validated.
- Added synthetic regression tests with no broker credentials and no broker calls.
- S1 adds immutable content-addressed candle versions, truthful component
  coverage, a versioned DST-aware market calendar, bounded OANDA history
  pagination, sealed direct backtest results, and persisted experiment/trial
  provenance. D01–D05 pass the S1 tests; D06's release authorization and trial
  registry are implemented, while durable job/report access and automatic gate
  evidence remain open for S6.
- S2 independently replays signed fills and source marks, enforces executable
  price/size/risk bounds, supports published as-of conversion and dated
  financing, and tests spread, conversion, and dependency-aware trade
  uncertainty. M01–M04 and D07 pass the S2 offline and CI gates; broker-calibrated
  costs and market evidence remain unavailable.
- S3 fixes conservative short notional, strategy exit/indicator edge cases,
  caller-context acceptance, immutable risk-input/decision provenance, and
  bounded redacted GET retries. The S3 mock-only gate passes locally and in
  exact-head CI; a broker/ledger snapshot producer is not connected, so
  production Practice dispatch remains denied.

Most recent **passing CI run on this branch**:
https://github.com/heidi-dang/oanda-forex-lab/actions/runs/51629446664
was superseded by
https://github.com/heidi-dang/oanda-forex-lab/actions/runs/51631012351
(commit `ef7c1f56feb48bae475ef72f791baf88f80db753`). The latest run includes offline
tests, lint, format, typing, frontend build, empty/prior-revision SQLite and
PostgreSQL migration drills, Chromium safety smoke, dependency audits and
full-history secret scan.

## Remaining mandatory blockers — NOT FIXED OR NOT VERIFIED
1. **Concurrency linearizability**: database generation, owner emergency-stop and single executor POST can race between the final state check and broker acceptance. Refreshing ORM state mitigates stale cache but is not an atomic external-order cancellation guarantee. A PostgreSQL multi-process barrier/locking test is required.
2. **Broker reconciliation**: durable history backfill, strict account mapping, missing stop/trade verification, gross vs net exposures, broker finance event coverage and edge-case recovery require independent verification with isolated synthetic fixtures. No live credential should be used for this work.
3. **Risk context authority**: the service no longer accepts caller `RiskContext`
   objects and persists immutable typed mock snapshot inputs. The actual
   reconciled broker/ledger snapshot producer and consistent transaction
   assembly remain unimplemented and unverified; production submission stays
   disabled until those are independently verified.
4. **Financial model**: S2 supports supplied dated rollover and conversion assumptions, but verified OANDA financing, actual execution cost, partial fills, liquidity, venue outages and broader currency-pair edge cases remain outside model fidelity.
5. **Research correctness and forward validation**: S1 now seals direct holdout results and persists experiment/trial/release authorization records. Durable jobs, holdout result access/recovery, automatic gate evidence, legacy provenance review, licensed market history and statistically meaningful out-of-sample/forward testing remain incomplete. Passing synthetic unit tests does not establish an edge.
6. **Phase 5 application**: authenticated account-summary, persistent/cancellable backtest jobs, activity/audit APIs, mobile responsive E2E and operational dashboard completeness remain incomplete.
7. **Deployment**: Replit Reserved VM, PostgreSQL backup/restore, TLS, credentials rotation, monitoring and operational runbook are not production verified.
8. **Full 33-finding audit closure**: every item in the audit requires independently traceable evidence, a test and reviewer signoff. Do not mark all issues closed based on this branch alone.

## Release and safety invariant
Keep `EXECUTION_MODE=simulation`, `BROKER_ORDER_SUBMISSION_ENABLED=false`, `PRACTICE_ORDER_SUBMISSION_APPROVED=false` as deployment defaults. Do not set real credentials, place any orders, or allow real-money execution. Do not merge this branch into `main` until review and tests satisfy the owner. An emergency stop in this implementation is a local *new-submission blocker*; it does not guarantee flattening existing broker exposure.

## Next engineering gates
1. S0–S3 passed their exact local and GitHub Actions acceptance gates; S3 is
   limited to mock snapshots and does not authorize Practice dispatch.
2. Complete S4's PostgreSQL concurrency, fault, replay and broker-egress-denial checks.
3. Complete S5's secure scoped API and migration evidence.
4. Complete S6's durable research jobs, report recovery and local-paper replay.
5. Complete S7's responsive authenticated UI and browser acceptance.
6. Complete S8's restore, monitoring, security and operational evidence; do not deploy or merge without approval.

No external broker operations were performed in this remediation branch.
