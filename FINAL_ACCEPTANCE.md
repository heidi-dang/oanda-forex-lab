# Final acceptance — OANDA Forex Lab remediation

## Decision

S0–S7 passed their documented engineering gates. S8's runbook, security
remediation, and hosted recovery drill passed. The supervised simulation-worker
follow-up passed local validation and hosted PostgreSQL CI on final worker-
safety commit `9ba4c1f`. The later alert-visibility follow-up passed local
validation and exact-head hosted CI; live Resend delivery remains disabled
and unverified despite the required secret keys being present. The token-gated
one-time owner setup flow was available in the development preview and passed
exact-head CI. The owner chose to keep `OWNER_SETUP_TOKEN` in Replit Secrets for
now. On 2026-12-28 the owner confirmed that setup and sign-in succeeded. The
password and session were not inspected by the agent, and the post-claim setup
status was not independently queried. The production
operations/release gate remains **blocked**. No deployment, merge to `main`,
live mode, or broker order was performed. The owner chose to complete G1/G2
first; development startup remains paused and broker submission remains
disabled.

The precision-corrected G1/G2 replacement cohort has completed and is frozen:
nine owner-scoped reports were persisted, all visible-ledger checks passed, and
all holdouts remain sealed. G1/G2 are still **INCONCLUSIVE** because the account-
specific fee and financing evidence is absent and the documented research gate
is not met. Quantitative results remain in the owner-scoped reports and are not
reproduced here pending license confirmation. Current public status documents
omit per-instrument outcomes; earlier branch history was not rewritten.

This report records evidence and residuals for every audit ID in the supplied
final production roadmap. “Verified” means the scoped code behavior has
automated evidence. It does not mean a broker contract, market edge, production
deployment, or production recovery was verified.

## Branch, commits, and Actions

- Repository: `heidi-dang/oanda-forex-lab`
- Branch: `audit-remediation-2026-12-25`
- Base: fetched `main` at `63e88dd30a8eeaaba513726d63a784b0a5879bda`
- Prior accepted S8 implementation head:
  `90407e739f2bec61bbae8b5da22c5b5685a158f0`
- Simulation-worker implementation commit:
  `7e5e333230a65150d76d52c6478d9ce49c05c0d8`; exact-head Actions passed.
- Development-supervisor test commit:
  `af7e145b8be2c8c4a7112b048e38ad02b7cb492d`; exact-head Actions passed.
- Final worker-safety commit:
  `9ba4c1fa565e083b48b204db26df34168b39ffcf`; exact-head Actions run
  [52035673227](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52035673227)
  passed all 35 steps with no skips, including the paused-mode readiness guard.
- Alert implementation commit `7ec2c70cebb51897a9da78a0e35ba42442219645`
  added the disabled-by-default Resend outbox, monitor, status, migration,
  dashboard, and offline tests. CI run 52040268606 found an outdated restored
  Alembic-version assertion; follow-up commit
  `5cc0f2132c657b360a4cd8c9352e21e3d9555d4b` corrected it, and exact-head
  Actions run
  [52040656688](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52040656688)
  passed. Evidence-documentation commit
  `44a74219d35f2e39ea5d33c25887a7670edfb10e` also passed exact-head CI run
  [52041186248](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52041186248).
- Development Practice configuration and evidence commit `11d14f1` was pushed
  to this branch; exact-head GitHub Actions run
  [52075463782](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52075463782)
  passed. It enables the guarded development configuration only; it does not
  add an order-intent entry route or UI.
- One-time owner setup commits
  `bf62e717670553805e6096e20a111760a96c1cd3`,
  `f4d3391e8669773800e53433690bbfd5f607fcdf`,
  `81fe1afbe5a573da6b85a22465df60e52a9b098f`, and
  `e0cfcb281cb0071c74c1cfb494a72a2c533d22f0` add the singleton owner credential,
  migration `0015_owner_credentials`, token-gated Argon2id setup, concurrent
  claim protection, and the PostgreSQL migration/backup checks. Exact-head
  Actions run
  [52109079207](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52109079207)
  passed all 35 steps with no skips.
- CI correction history: run
  [52105351962](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52105351962)
  found a backup/restore revision expectation still set to `0014`; run
  [52107128086](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52107128086)
  found a PostgreSQL check-constraint text-normalization assumption; and run
  [52108822562](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52108822562)
  found that the concurrent-claim test treated Argon2 password mismatch as an
  unhandled exception. The commits above corrected each issue; run 52109079207
  passed the final code head. Documentation commit
  `0c7c1661dd208a221414e8868f6a69f7aac1b4b9` then passed all 35 steps in
  [run 52109879712](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52109879712).
- No merge to `main` occurred.
- Accounting precision fix
  `7d54f17876410de0cf0ed124d6085919b6dd3147` passed exact-head Actions run
  [52231242949](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52231242949).
  The preregistration amendment
  `3bb1eb29132391a30d863de4cf1fd5ce8ffd24a2` passed
  [52231923126](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52231923126).
  Later provenance and outcome-redaction commits changed documentation only;
  path filters did not start Actions for those commits. Final research-status
  and acceptance documentation commit
  `23a7689f14f2af06999d155b8374bbdfae00f5dc` passed exact-head run
  [52250655659](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52250655659).

| Stage | Accepted implementation commit | Exact-head GitHub Actions |
|---|---|---|
| S0 | `201e507192348ec7d0a537fe4bf05bb9cf82f482` | [51610924815](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/51610924815) |
| S1 | `cdbd9f5eec5aaa34d94dffad9569a269dd0389a1` | [51615988701](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/51615988701) |
| S2 | `4c89506af380fbf59029e3e6cdd2940f27720081` | [51623028144](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/51623028144) |
| S3 | `ef7c1f56feb48bae475ef72f791baf88f80db753` | [51631012351](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/51631012351) |
| S4 | `c43e2bd1e68d194658417973fe19544c4bd97ba9` | [51701146183](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/51701146183) |
| S5 | `9f963d0e8e37490e3ed9d6f1877331701552b271` | [51711147217](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/51711147217) |
| S6 | `99e667da84857f43d881149411439a0aaaa50d6d` | [51742675275](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/51742675275) |
| S7 | `51f3ab8bf324de1d66043fafd92230dd7d4b92c3` | [51961448815](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/51961448815) |
| S8 | `90407e739f2bec61bbae8b5da22c5b5685a158f0` | [51963987685](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/51963987685) |

S7 evidence/status commit `3e4b3566f1bf8ac2f4a861173b87c223b3d94324` also passed
[Actions run 51961910353](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/51961910353).
S8 operations commit `4ad8f5cde18c297f68c80a10ad2276a31574ffbe` passed
[Actions run 51963602689](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/51963602689);
the final S8 head above includes additional isolation so its test-only
recovery drill does not load runtime owner or broker secrets.

## Final verification

| Check | Result |
|---|---|
| `bash scripts/verify.sh` (alert follow-up) | **PASS** — 289 passed, 10 PostgreSQL-only tests skipped locally, 0 failed; 84.86% total coverage. Ruff, mypy, Python audit, SQLite migration drills, OpenAPI contract, workspace/frontend typechecks, and frontend build passed. |
| `pnpm --filter @workspace/oanda-forex-lab run test:e2e` | **PASS** — 12 Chromium tests, including alert status display. |
| `pnpm --filter @workspace/oanda-forex-lab run test:e2e:fullstack` | **PASS** — 1 authenticated FastAPI browser test using a synthetic owner and temporary SQLite database; alert status fields rendered. |
| Exact-head GitHub Actions at alert follow-up head | **PASS** — run 52040656688 passed hosted PostgreSQL tests/migrations, backup/restore, browser checks, audits, and secret scan; the documentation head also passed run 52041186248. The earlier run 52040268606 failed only because the restore revision assertion still expected 0013; the subsequent commit corrected it to 0014. |
| Exact-head GitHub Actions at owner-setup code head `e0cfcb2` | **PASS** — [run 52109079207](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52109079207), all 35 steps succeeded with no skips; 324 passed, 0 failed, 85.15% coverage. PostgreSQL concurrency/migration/restore checks, both browser suites, dependency audits, and full-history secret scan passed. |
| `bash scripts/verify.sh` after accounting precision fix | **PASS** — 321 passed, 12 PostgreSQL-only tests skipped locally, 84.99% coverage; Ruff, formatting, mypy, OpenAPI, migrations, workspace typechecks, and build passed. |
| Exact-head Actions after accounting precision fix | **PASS** — [run 52231242949](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52231242949). |
| Exact-head Actions after preregistration amendment | **PASS** — [run 52231923126](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52231923126). |
| `pnpm audit --prod` | **PASS** — no known production Node vulnerabilities. |
| Replit dependency audit | **PASS at the accepted S8 head** — 0 findings at all severities after updating the vulnerable transitive `postcss-selector-parser` to 6.1.6. The worker follow-up adds no package dependencies; the Replit audit was not rerun for it. |
| Replit SAST / HoundDog | **PASS at the accepted S8 head** — 0 SAST findings (`incomplete: false`); 0 HoundDog findings. These scans were not rerun for the worker follow-up. |
| Local full-history Gitleaks | **PASS at the accepted S8 head** — 134 committed revisions scanned; no leaks found. The hosted secret scan passed again on final worker-safety commit `9ba4c1f`. |

The secret scan has one fingerprint-specific allowlist entry for a synthetic
idempotency-key value in a historical test fixture. It does not suppress
unrelated matches; the local full-history and hosted scans passed.

Twelve local PostgreSQL-only tests skip because this workspace has no
`TEST_POSTGRES_URL`; the latest exact-head hosted run executed them and reported
324 passed with no skips. That run emitted six test warnings. The full build
reports a roughly 517 KB JavaScript chunk warning. The owner confirmed that the
one-time setup and sign-in succeeded in Preview. This user-reported result is
not an independent inspection of the password or session. The token remains in
Replit Secrets at the owner's request; the database credential row prevents
another setup claim.

The S8 restore fixture writes only to a loopback PostgreSQL database named
`oanda_test` with `APP_ENV=test`. It restores a synthetic paused simulation
portfolio and verifies that its open paper lot, ledger fill, equity snapshot,
and paused state survive the snapshot. It does not verify a production backup
provider.

## Supervised simulation-worker follow-up

- The worker now runs as a separate process under a PostgreSQL session-level
  advisory lock. API readiness and job admission fail closed when the lock is
  absent. The production API role never starts worker threads.
- Worker configuration is limited to a PostgreSQL database URL and safe-mode
  flags. Owner, session, and OANDA credentials are not loaded by the worker CLI.
- `bash scripts/verify.sh`: **PASS** — 270 passed, 10 PostgreSQL-only tests
  skipped locally, 84.77% coverage. Ruff, mypy, the Python dependency audit,
  SQLite migration drills, 44-operation OpenAPI contract, workspace/frontend
  typechecks, and production build passed.
- `pnpm --filter @workspace/oanda-forex-lab run test:e2e`: **PASS** — 12
  Chromium tests. `pnpm --filter @workspace/oanda-forex-lab run
  test:e2e:fullstack`: **PASS** — 1 authenticated FastAPI browser test.
- Five worker lock, status, shutdown, thread-loss, and process-crash tests
  require hosted PostgreSQL; they are skipped locally because
  `TEST_POSTGRES_URL` is not configured.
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
  all 35 steps passed with no skips. The run includes hosted PostgreSQL tests,
  both browser suites, dependency audits, and the secret scan.
- The production build still reports a 517.30 KB JavaScript chunk warning;
  pytest reports two upstream Starlette/httpx deprecation warnings.

## Safety-alert delivery follow-up

- The authenticated overview and system-status contract now show alert
  configuration, monitor freshness, delivery state, pending/failed counts,
  sanitized error code, and timestamps. Alert health remains separate from
  worker readiness.
- The separate paused-simulation monitor holds its own PostgreSQL advisory lock,
  records unavailable/recovered transitions in a durable outbox, and uses a
  fixed Resend endpoint with idempotency, no redirects, bounded timeouts, and
  at most three persisted delivery attempts.
- Offline tests cover success, timeout, rejection, redirect refusal, bounded
  retries, final-attempt crash recovery, duplicate suppression, worker recovery,
  CLI fail-closed behavior, and secret/error redaction. Tests stub the provider;
  none contacts Resend.
- SQLite migration upgrade/downgrade passed. The exact-head hosted CI run
  [52040656688](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52040656688)
  passed with PostgreSQL migration and backup/restore checks.
- The three required Replit Secret keys are present, but values were not read
  and live provider authentication/delivery were not tested. `ALERTS_ENABLED`
  stays false, and no live email or provider request was made. There is no
  production alert-monitor supervisor or production migration.
- See [`docs/evidence/alert-delivery.md`](docs/evidence/alert-delivery.md).

## Queued simulation progress follow-up

- System status now exposes queue progress independently from worker process
  health: `unknown`, `idle`, `queued`, `progressing`, or `stale`, with queued,
  running, stale counts and the most recent active-job heartbeat.
- Running work is stale after a 60-second heartbeat age or lease expiry. Queued
  work is stale 60 seconds after its most recent state update; requeued work uses
  its new update time rather than its original creation time.
- The overview labels the research worker process separately from queue state,
  and shows counts and last heartbeat without exposing job IDs or owner data.
- `bash scripts/verify.sh`: **PASS** — 298 passed, 10 PostgreSQL-only tests
  skipped locally, 84.88% coverage; lint, mypy, dependency audit, migration
  drills, OpenAPI validation, typechecks, and build all passed.
- `pnpm --filter @workspace/oanda-forex-lab run test:e2e`: **PASS** — 12 tests.
  `pnpm --filter @workspace/oanda-forex-lab run test:e2e:fullstack`: **PASS** —
  1 authenticated API/browser test.
- Implementation commit `ce1fedcd6dd9d0a1b33ca8118dcf215a77b090d4` passed
  exact-head GitHub Actions run
  [52065266189](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52065266189),
  including hosted PostgreSQL checks, both browser suites, audits, and the
  secret scan.
- Test-refinement commit `ed127fb272335a17d258853be83d9c4e9d6be3da` passed
  exact-head Actions run
  [52066163909](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52066163909).
  Status-documentation commit `55eb7e7abbeb646b54704914ed16964c89284b41`
  passed run
  [52065760588](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52065760588).
- The development preview returns queue `unknown` without a configured
  database, while reporting broker order submission disabled. This is expected.
- No migration, broker access, email, deployment, production database access,
  or `main` merge was performed.

## Abrupt worker process recovery follow-up

- The new PostgreSQL integration test starts the production advisory-lock code
  in isolated worker subprocesses and uses only a synthetic queued job. A second
  process cannot acquire the lock while the first is alive; after SIGKILL,
  PostgreSQL releases the lock; the replacement acquires it without executing
  the completed synthetic job twice.
- The child process uses only the test database URL and a unique schema. Broker,
  owner, session, and alert credentials are removed from its environment;
  simulation mode, paused startup, and disabled broker submissions are forced.
- Focused local test: **PASS** — 9 passed and 5 PostgreSQL-only cases skipped;
  lint, formatting, and syntax checks passed. The complete local verification
  passed 298 tests with 11 PostgreSQL-only skips and 84.88% coverage.
- Final test commit
  `8ad59728474f43b0a157f1d012c25ffdde763527` passed exact-head
  [GitHub Actions run 52069127104](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52069127104):
  309 Python tests passed with no skips, both browser suites passed (12 and 1),
  and every migration, restore, audit, build, and secret-scan step passed.
- No broker request, email, deployment, production database access, or `main`
  merge occurred.

## G1/G2 registered research rerun

- The precision-corrected replacement cohort was registered before results were
  inspected. All nine records retained the preregistered candidate universe,
  private H1 datasets, configurations, assumptions, and analysis windows.
- The replacement cohort completed with nine successful trials and nine
  owner-scoped reports. All nine experiments are frozen with one trial each.
  Every visible strategy/no-trade ledger replay passed. All holdouts remain
  sealed, and no holdout-release record exists.
- The original cohort remains unchanged: four successful reports, one failed
  attempt, and four unstarted records. The failed attempt was not erased or
  retried in place. Both cohorts contain 14 attempted trials and 13 persisted
  reports in total.
- Each replacement record has a null optional trusted-revision field because
  this runtime does not inject a revision marker. Its immutable implementation
  hash and dependency-lock hash matched the corrected source and `uv.lock`;
  the exact source commit is listed above and in the preregistration.
- G1/G2 remain **INCONCLUSIVE**. The exact account fee tier and full-history
  financing inputs remain unverified, and the documented G2 criteria are not
  all met. Detailed quantitative outcomes remain owner-scoped and are not
  included in this public report pending license confirmation.
- No OANDA request was made during the research rerun. No broker order,
  deployment, production database access, or merge to `main` occurred; startup
  remains paused and broker submission remains disabled.

## Audit finding dispositions

| ID | Disposition | Evidence and remaining limitation |
|---|---|---|
| O01 | **Partial** | A separate simulation worker and alert monitor entry point, PostgreSQL singleton locks, worker-aware readiness, durable alert outbox, and safe alert status are implemented. Local tests and hosted PostgreSQL checks pass. No production process supervisor, trusted proxy boundary, or deployment is configured; Resend delivery remains disabled and unverified. |
| O02 | **Verified** | Exact-head CI runs in the stage table passed locked installs, PostgreSQL tests/migrations, restore, browser tests, dependency audits, and Gitleaks. |
| D01 | **Verified** | [`docs/evidence/S1.md`](docs/evidence/S1.md): walk-forward processing is restricted to the development prefix; suffix-mutation regressions cover visible results and exports while the holdout remains sealed. |
| D02 | **Verified** | S1 canonical hashes and candle validation cover component availability, coherent OHLC, alignment, and caller-supplied hash rejection. Existing unassessed datasets are not relabeled as validated. |
| D03 | **Partial** | S1 stores new observations under immutable dataset versions and tests conflicting reruns. Legacy manifests remain `legacy_unassessed`; they were not independently revalidated. |
| D04 | **Verified** | S1 bounded cursor pagination tests enforce per-page, page-count, and total-observation limits. The fetch path was tested with synthetic fixtures only. |
| D05 | **Partial** | S1 distinguishes weekly scheduled closures from open-session gaps and supports supplied holiday intervals. No external holiday calendar feed is configured. |
| D06 | **Verified** | S1/S6 persist trial numbering, frozen inputs, owner authorization, job/report provenance, sealed holdout exports, and append-only lifecycle records. Holdout results remain unavailable through the product API. |
| D07 | **Verified with limitation** | [`docs/evidence/S2.md`](docs/evidence/S2.md): spread, conversion, and financing sensitivities, uncertainty intervals, and daily-boundary conventions are explicit and tested. Inputs remain synthetic; no market-cost realism is claimed. |
| M01 | **Verified** | S2 adverse stop/gap settlement precedes insolvency termination; terminal equity, exposure, and reason are tested. Evidence is simulator-only. |
| M02 | **Verified** | S2 independently rebuilds accounting from fills, assumptions, and source marks and rejects corrupted or missing evidence. It is not independent validation against a live broker ledger. |
| M03 | **Verified with limitation** | S2/S3 enforce side-aware price rounding, positive bounds, quantity and notional limits, and risk after costs. OHLC stop timing remains an approximation. |
| M04 | **Partial** | S2 adds dated conversion and financing observations and labels the legacy fixed per-bar proxy as synthetic. No actual historical cross-rate or broker financing feed was validated. |
| M05 | **Verified** | [`docs/evidence/S3.md`](docs/evidence/S3.md): reducing exits precede entry-only filters, invalid ATR prevents entry, and frozen parameter drift is detected. No strategy profitability is established. |
| M06 | **Partial** | S3 binds persisted risk decisions to typed inputs, reservations, and approved versions. No authoritative live-account snapshot producer is connected; Practice submission remains disabled. |
| E01 | **Verified for mock/CI scope** | [`docs/evidence/S4.md`](docs/evidence/S4.md): PostgreSQL fencing, concurrent admission, dispatch cutoffs, and uncertain outcomes are tested with injected transports. A request already sent cannot be recalled. |
| E02 | **Partial** | S4 preserves fault/paused state. The worker follow-up makes API readiness fail closed and the alert follow-up records worker loss/recovery and displays delivery failures. No external email was sent; production supervision, owner approval, and live delivery verification remain outstanding. |
| E03 | **Partial** | S4/S6 provide mock risk-reduction workflows and deterministic local paper replay. There is no production broker close/flatten transport; the simulation worker is not deployed under a production supervisor. |
| E04 | **Verified for mock transport** | S4 tests correlation, mismatched/partial acknowledgements, uncertain outcomes, and no automatic retry. No live OANDA request or broker acknowledgement was used. |
| E05 | **Partial** | S4 reconciles scoped transactions, cursors, costs, and protective-state evidence from fixtures. Official nested protective-stop contract compatibility and a real authoritative account snapshot remain unverified. |
| E06 | **Verified** | S4 uses a stable account HMAC key separate from session signing, pauses on identity changes, and tests scoped reads and cursor isolation. |
| E07 | **Verified with limitation** | S3 tests fixed-host GET-only behavior, shared request budgets, bounded retry/backoff, and log redaction with fixtures. No external broker service was contacted. |
| A01 | **Verified** | [`docs/evidence/S5.md`](docs/evidence/S5.md): validation errors are sanitized, request sizes and login rates are bounded, and auth/session behavior is tested without real credentials. The one-time owner setup requires a 32+ character secret token, uses constant-time comparison and rate limits, stores only an Argon2id hash, and permits one database claim under PostgreSQL concurrency tests. The owner confirmed successful setup and sign-in in Preview on 2026-12-28; the agent did not inspect the password or session. |
| A02 | **Partial** | S5/S7 provide authenticated, bounded, typed API routes and generated OpenAPI validation (44 operations). SSE is not implemented and production route mapping was not deployed or verified. |
| A03 | **Partial** | S5/S6 add durable owner-scoped persistence and migration drills; migration `0015_owner_credentials` passed fresh/prior-revision PostgreSQL upgrade and backup/restore CI checks. S8 tests restore with an open synthetic paper lot. Production backup retention and production restore remain untested. |
| F01 | **Verified** | [`docs/evidence/S7.md`](docs/evidence/S7.md): missing account balance, NAV, P&L, and risk-budget values remain explicitly unknown rather than fabricated. |
| F02 | **Verified with limitation** | S6/S7 display dataset provenance, durable jobs and report IDs, cancellation, freeze, sealed exports, costs, and local-paper replay. Rich UI fixtures are synthetic; no market edge is implied. |
| F03 | **Partial** | S7 shows persisted, paginated and source-separated activity. Time, strategy, and text filters apply to the currently loaded page and are labeled accordingly. |
| F04 | **Partial** | S7 locks unknown/fault states and separates pause, emergency stop, and mock-only flatten. No real broker close/flatten is available or tested. |
| F05 | **Verified** | S7 clears authenticated query/mutation state on logout and 401 expiry and prevents prior-session cache reuse; freshness is not presented as guaranteed live data. |
| F06 | **Verified** | S5/S7 clear password state and test expiry, unauthorized navigation, failed login, logout, and re-login with synthetic sessions. |
| F07 | **Partial** | S7 browser checks cover target widths, light/dark, enlarged text, keyboard focus, control names, and touch targets. No physical screen-reader device test was performed. |
| F08 | **Partial** | S5/S7 verify same-origin FastAPI flows and generated API contract. Production proxy routing was not deployed; the development preview still uses development-only routing. |

## Acceptance gates

| Gate | Decision | Reason |
|---|---|---|
| S0–S7 engineering gates | **PASS** | Each stage has evidence and an exact-head successful Actions run. The later owner-setup code head `e0cfcb2` also passed all 35 Actions steps in [run 52109079207](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52109079207). |
| S8 development evidence | **PASS** | Runbook, security scans, dependency fix, and open-paper-position PostgreSQL restore test passed locally/hosted as applicable. |
| S8 production operations/release | **BLOCKED** | Worker and alert-monitor code exist, but production supervision, configured and live-tested external alert delivery, production backup/restore, and independent owner review remain. No deployment was authorized. |
| G0 engineering/isolation | **NOT PASSED** | Production supervision, operations, and independent review remain outstanding. |
| G1 data/accounting | **INCONCLUSIVE** | Three private OANDA Practice H1 datasets pass candle-integrity and gap-classification checks and clear the roadmap's two-year coverage threshold; exact coverage and manifest identities remain private. The owner selected raw-spread-plus-commission pricing. A bounded intraday cost-path diagnostic passed independent ledger replay for each research instrument using provisional OANDA Australia standard fees, one-tick slippage, and 2x conversion stress; it excluded rollover financing and is not G1 acceptance. The exact account fee tier, account-specific historical pricing, full-history financing, and empirical slippage remain unverified. |
| G2 historical research | **NOT PASSED; INCONCLUSIVE** | Nine preregistered replacement trials completed and their reports are frozen and owner-scoped. All holdouts remain sealed; the documented G2 criteria are not all met. Quantitative and per-instrument results remain private pending license confirmation. No strategy is approved for Practice. |
| Phase 5 code/UI | **Engineering PASS; owner review pending** | Responsive authenticated browser and API tests passed; no owner sign-off was performed. |
| Phase 6 operations/deployment | **BLOCKED** | Simulation worker and disabled-by-default alert code are implemented; production service supervision, live delivery verification, and deployment are not configured or approved. |
| G3 forward Practice | **NOT STARTED; BLOCKED ON G1/G2 AND ORDER-PATH INTEGRATION** | Core risk/execution code defaults G1/G2 to false, requires evidence hashes for passed gates, and persists a blocked intent before the order transport when either gate is missing. A recent-owner/CSRF-protected preflight endpoint checks owner-scoped approved strategy and risk-policy versions, returns blockers, and explicitly creates no intent or order. The passing offline suite confirms no transport call on failed gates. No trusted production gate-evidence/risk-snapshot provider, strategy-signal source, or order-dispatch route exists. The owner chose to complete G1/G2 first; no forward observation period or trade-count evidence was collected, no strategy is approved, and no Practice order was submitted. |
| G4 independent operations review | **NOT PASSED** | No independent reviewer performed deployment or fault-drill acceptance. |
| G5 live trading | **PROHIBITED** | No live adapter, live-mode switch, or automatic promotion was added. |

## Safety and remaining limitations

- Simulation remains the default. Development is configured for read-only
  Practice access with startup paused and broker order submission disabled,
  because G1/G2 are incomplete and no strategy is approved. Readiness returned
  HTTP 200 with `ready=true`, `state=paused`, and
  `brokerOrderSubmissionEnabled=false`. No user-facing/API order-intent creation
  or dispatch route exists yet. No order was sent; production remains untouched.
- User-authorized OANDA Practice requests were GET-only. They verified the
  research instruments and retrieved historical candles for the private
  development database; no account identifier, balance, market prices, or
  price-derived coverage details were committed. No broker mutation or order
  was sent. See
  [`docs/evidence/practice-account-connectivity.md`](docs/evidence/practice-account-connectivity.md)
  and [`docs/evidence/g1-g2-market-data.md`](docs/evidence/g1-g2-market-data.md).
- The completed research rerun used previously stored private candles and made
  no broker requests. G1/G2 remain inconclusive; the strategy-order preflight
  stays blocked and no strategy is approved. Per-instrument outcomes are absent
  from current public reports; the older Git history is unchanged.
- Development PostgreSQL was advanced from migration `0002_market_data` to
  `0015_owner_credentials`; Alembic and the Replit development database report
  that head. Before the first claim, the restarted API reported owner setup
  available and readiness HTTP 200 in paused Practice mode. This did not access
  production.
- `OWNER_SETUP_TOKEN` remains in Replit Secrets at the owner's request. The
  owner confirmed on 2026-12-28 that setup and sign-in succeeded. The agent did
  not inspect the submitted password or session and did not query setup status
  again after the claim. The credential row prevents setup from being claimed
  again while the token remains configured.
- `APP_ENV=test EXECUTION_MODE=simulation TRADING_STARTUP_STATE=paused
  BROKER_ORDER_SUBMISSION_ENABLED=false PRACTICE_ORDER_SUBMISSION_APPROVED=false
  PRACTICE_ACCOUNT_IS_DEDICATED=false PRACTICE_CLIENT_EXTENSIONS_SUPPORTED=false
  bash scripts/verify.sh`: PASS — 304 passed, 11 skipped, two deprecation
  warnings. Skipped cases require separately configured PostgreSQL integration
  test databases. Frontend typechecks and production build passed; the existing
  bundle-size warning remains. Exact-head GitHub Actions run
  [52097271239](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52097271239)
  passed for cost-ledger commit `55419c6496bc47b3e17208fcef1aa57b27777c3f`.
- `uv run --project . --locked python -m scripts.g1_cost_ledger_audit`: PASS
  for the bounded private-data diagnostic. The script uses GET-only Practice
  reads, emits no prices, account balance, P&L, or dataset identifiers, and
  explicitly does not validate financing or the account's exact fee tier.
- No production database or production snapshot was accessed.
- The Replit readiness 503 without configured owner authentication/database is
  expected; it is not a production-health certification.
- The local-paper ledger is synthetic. The code and tests do not prove
  profitability, venue liquidity, real broker fills, or the viability of a
  strategy.
- The test process loaded credentials only from Replit Secrets and did not read
  the chat message. Rotate the chat-exposed token if it matches the stored
  secret.

**Final decision: S0–S8 and worker checks passed their documented development
engineering gates. Queue visibility and abrupt process-recovery follow-ups
passed exact-head hosted PostgreSQL CI. The one-time owner setup code and
migration passed exact-head CI, and the owner confirmed successful setup and
sign-in in Preview on 2026-12-28. The registered G1/G2 replacement cohort
completed with sealed holdouts, but the gates remain inconclusive because
account-specific fee/financing evidence is missing and the documented research
criteria are not all met. Quantitative research remains owner-scoped. Development
stays paused with broker submission disabled; no order has been submitted.
Production acceptance remains blocked; do not deploy, merge, or enable Practice
order execution in production. Live trading remains prohibited.**
