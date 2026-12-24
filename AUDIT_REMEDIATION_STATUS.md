# Audit remediation status — 2026-12-25

Base: `main` at `c5b8cf1d46845dca755ab52c2cc5956c9d1f79a1`. This branch addresses a **subset** of the 33 findings in the independent `AUDIT.md` and `PHASE5_FIX_PLAN.md` delivered separately to the owner. **This document is not a release certificate.**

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

Most recent **passing CI run on this branch**: https://github.com/heidi-dang/oanda-forex-lab/actions/runs/51605442898 (commit `f0438fb1`). It includes existing offline tests, lint, format, typing, frontend build, database migration drill, dependency audit and secret scan.

## Remaining mandatory blockers — NOT FIXED OR NOT VERIFIED
1. **Concurrency linearizability**: database generation, owner emergency-stop and single executor POST can race between the final state check and broker acceptance. Refreshing ORM state mitigates stale cache but is not an atomic external-order cancellation guarantee. A PostgreSQL multi-process barrier/locking test is required.
2. **Broker reconciliation**: durable history backfill, strict account mapping, missing stop/trade verification, gross vs net exposures, broker finance event coverage and edge-case recovery require independent verification with isolated synthetic fixtures. No live credential should be used for this work.
3. **Risk context authority**: the practice engine presently accepts some caller-provided risk fields; an authoritative broker-and-ledger snapshot builder must replace client-controlled inputs before broker submission is permitted.
4. **Financial model**: verified OANDA financing, actual execution cost, rollovers, conversion history, partial fills, liquidity, venue outages and currency-pair edge cases remain outside model fidelity.
5. **Research correctness and forward validation**: trial registry, holdout research governance, historic market provenance and statistically meaningful out-of-sample and forward testing are not complete. Passing synthetic unit tests does not establish an edge.
6. **Phase 5 application**: authenticated account-summary, persistent/cancellable backtest jobs, activity/audit APIs, mobile responsive E2E and operational dashboard completeness remain incomplete.
7. **Deployment**: Replit Reserved VM, PostgreSQL backup/restore, TLS, credentials rotation, monitoring and operational runbook are not production verified.
8. **Full 33-finding audit closure**: every item in the audit requires independently traceable evidence, a test and reviewer signoff. Do not mark all issues closed based on this branch alone.

## Release and safety invariant
Keep `EXECUTION_MODE=simulation`, `BROKER_ORDER_SUBMISSION_ENABLED=false`, `PRACTICE_ORDER_SUBMISSION_APPROVED=false` as deployment defaults. Do not set real credentials, place any orders, or allow real-money execution. Do not merge this branch into `main` until review and tests satisfy the owner. An emergency stop in this implementation is a local *new-submission blocker*; it does not guarantee flattening existing broker exposure.

## Next engineering gates
1. Add deterministic multi-process PostgreSQL concurrency tests for owner emergency-stop and in-flight send. Define fail-safe behaviour and prevent arming while uncertain exposure exists.
2. Build server-owned risk context exclusively from correlated OANDA Practice read-only account snapshots and persisted reservations. Fail closed on missing conversions, stale streams, unknown orders and missing stops.
3. Add broker transaction/snapshot replay fixtures for wrong direction, account mismatch, unknown stop, netting, partial fills and cursor advancement.
4. Implement the remaining Phase 5 APIs, persistence and responsive authenticated E2E; keep demo-only.
5. Re-run full CI and repeat independent acceptance audit before declaring Phase 5 complete.

No external broker operations were performed in this remediation branch.
