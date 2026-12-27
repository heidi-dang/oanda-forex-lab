# Operations and recovery runbook

## Current operating boundary

This branch is not approved for deployment. The default mode remains
`simulation`. The development environment has owner-approved OANDA Practice
read-only access configured, with startup paused and broker order submission
disabled while G1/G2 remain incomplete; no Practice order has been submitted.
There is no order-intent creation or dispatch route in the app yet. Production
remains untouched. This runbook does not authorize a deployment, production
Practice execution, or live trading.

The existing `.replit` deployment target is autoscale. The API launcher runs one
Uvicorn process with proxy-header trust disabled. Development runs research and
local-paper workers under an in-process supervisor. Production API processes do
not start workers; `python -m backend.worker_main` is the separate
simulation-only worker entry point. It is not configured under a production
process supervisor and has not been deployed. Do not deploy long-lived workers
on autoscale or change `APP_ENV` to production expecting the API to start them.

### Recommended topology, partly implemented but not deployed

1. Serve the web app and same-origin FastAPI API behind a TLS-terminating,
   explicitly trusted proxy. Keep the API process stateless and do not trust
   forwarded headers until the proxy boundary is configured and tested.
2. Run `python -m backend.worker_main` as one separately supervised worker
   process on a single-instance service. The process holds a PostgreSQL
   advisory lock shared with API readiness checks; a second process exits rather
   than starting duplicate research or paper workers. The lock is released when
   its database session closes after normal shutdown or process loss.
3. Keep schema migration as a separate, reviewed maintenance action. Do not run
   DDL from application startup.
4. Run `python -m backend.alerts.main` as one separately supervised monitor
   process. It has its own PostgreSQL advisory lock, observes simulation-worker
   readiness transitions, and dispatches a durable outbox. It does not load
   owner, session, or OANDA credentials.
5. Keep Practice order submission disabled in development until G1/G2 pass and
   a strategy is approved, and disabled in production until a separate
   production review and approval. The development Practice path remains paused
   and has no user-facing order-entry workflow; it is not exercised by this
   simulation-worker topology.

The worker and alert-monitor entry points, singleton locks, alert outbox, and
worker-aware API status are implemented and locally testable. Resend was selected
but its connection card was declined; no Resend credential or recipient is
configured, and no email was sent. A production process supervisor, migration
operator flow, trusted proxy boundary, tested live delivery, and owner-approved
deployment configuration remain unimplemented or unverified. No paid resource
or deployment was created for this remediation.

## Start and verify locally without broker credentials

Local and CI verification uses synthetic inputs and does not need an OANDA
token, account ID, owner password, or production database.

1. Install the locked workspace dependencies with `pnpm install
   --frozen-lockfile`.
2. Install the locked Python dependencies with `uv sync --locked`.
3. Run `bash scripts/verify.sh`.
4. Run `pnpm --filter @workspace/oanda-forex-lab run test:e2e`.
5. Run `pnpm --filter @workspace/oanda-forex-lab run test:e2e:fullstack`.
6. Inspect the GitHub Actions run attached to the exact commit before
   accepting it. Do not skip failed migration, browser, audit, or secret-scan
   steps.
7. To run the local simulation worker, configure the same local PostgreSQL
   database used by the API, apply migrations separately, and start exactly one
   `uv run --locked python -m backend.worker_main` process. Keep
   `EXECUTION_MODE=simulation`, `TRADING_STARTUP_STATE=paused`, and
   `BROKER_ORDER_SUBMISSION_ENABLED=false`. The worker refuses non-PostgreSQL
   databases, incomplete schemas, and non-simulation or submission-enabled
   settings. It reads only `DATABASE_URL` and those three safety settings; it
   does not load owner, session, or OANDA credentials, run migrations, or
   contact OANDA. Provide the database URL through the process environment or a
   local secret store, not a command-line argument.

For a local owner session, create the Argon2id password hash with
`uv run --locked python scripts/create_owner_hash.py`. Keep the password and
hash out of chat and source control. Supply environment values only through the
appropriate local secret store; tests do not require them.

## Health and readiness

- `GET /api/healthz` reports whether the API process can answer. It does not
  prove that PostgreSQL, workers, OANDA, or market data are available.
- `GET /api/v1/health/ready` checks owner authentication configuration,
  database connectivity, required schema, and Practice runtime safety when
  Practice mode is selected. A 503 is a fail-closed signal; preserve its reason
  and do not relabel it healthy.
- `GET /api/v1/system/status` reports the configured mode and safe runtime
  state, including `researchWorkerReady` and `paperWorkerReady`. It does not
  expose broker credentials, the full broker account ID, alert credentials,
  sender address, or recipient address. It also reports alert configuration,
  monitor freshness, delivery state, pending/failed counts, and a bounded
  provider error code.
- In development and production, readiness checks whether the single simulation
  worker process holds the PostgreSQL advisory lock. A missing lock reports
  `research_worker_unavailable` and `paper_worker_unavailable`, and job-start
  endpoints fail closed. This proves process/child-thread availability, not
  queue progress or alert delivery.
- No external paging or alert-delivery integration is configured. A failed
  alert-delivery path has not been exercised; passing health checks do not
  demonstrate alerting.

## Safety-alert configuration and verification

Resend is the owner-selected provider. External email delivery remains off until
the owner stores all three values in Replit Secrets and explicitly enables
`ALERTS_ENABLED`:

- `RESEND_API_KEY`
- `ALERTS_FROM_EMAIL` — a sender address verified in the Resend account
- `ALERTS_TO_EMAIL` — the owner-selected alert recipient

The application calls only the fixed HTTPS endpoint
`https://api.resend.com/emails`, uses a bounded timeout and a unique idempotency
key, and never follows redirects. It stores safe error codes, not provider bodies,
email addresses, or credentials. A request is attempted only when delivery is
enabled and all required settings pass validation.

After a reviewed PostgreSQL migration, start exactly one alert monitor process
under a long-lived supervisor with the paused simulation settings used by the
simulation worker. The monitor observes worker readiness transitions and sends
through the durable outbox. It uses a separate advisory lock from the simulation
worker; a second monitor exits without duplicating delivery.

To verify delivery, inspect `/api/v1/system/status` for `alertsConfigured`,
`alertMonitorState`, `alertDeliveryState`, pending/failed counts, and the
sanitized last error code. The owner may explicitly run
`uv run --locked python -m backend.alerts.main --send-test` after configuration;
this sends one real verification email to `ALERTS_TO_EMAIL`. Automated tests
never invoke this command or contact Resend.

Resend timeouts, network failures, rate limits, and server errors receive at most
three attempts with persisted backoff. Permanent rejection stops retries.
Delivery failure remains visible as `degraded` and never changes worker
readiness to healthy. If the monitor heartbeat is stale or delivery is
unavailable, keep simulation jobs paused, inspect the sanitized status and
database outbox, and restore the alert channel before relying on notifications.
No alternate provider or automatic failover is configured.

The implementation follows Resend's
[Send Email API](https://resend.com/docs/api-reference/emails/send-email) and
[idempotency-key contract](https://resend.com/docs/dashboard/emails/idempotency-keys).

## Database migration and recovery

### Migration failure

1. Stop the release before starting another migration or application version.
2. Capture the exact commit, failing migration revision, sanitized logs, and
   database version. Do not copy database URLs, passwords, session cookies, or
   request bodies into an issue or chat.
3. Keep the application paused and do not attempt automatic production
   downgrades. Review the migration and its forward repair with a disposable
   database first.
4. If recovery requires a snapshot, restore it to an isolated database and
   verify schema revision, owner-scoped records, audit history, and open
   local-paper lots before reconnecting any application.
5. For managed production PostgreSQL, use the platform's supported database
   backup/restore and schema-change flow only after owner approval. This branch
   did not connect to or modify a production database.

### Backup and restore

The hosted CI backup/restore drill creates only a synthetic simulation portfolio
with one open paper-position lot, one ledger fill, and one equity snapshot. It
restores the database and verifies that all of these records remain present and
the portfolio remains paused. This is test-database evidence, not a production
backup or restore exercise.

For an actual recovery, keep API and worker processes stopped while the
snapshot is restored. Restore into an isolated database first. Verify the
Alembic revision and exact portfolio/ledger/position cursors. Do not infer
broker exposure from a local-paper position. The local-paper service returns
interrupted running portfolios to paused state on recovery; a restored
production worker must remain stopped until its own recovery path is approved
and tested.

## Unknown state, disconnect, or database outage

1. Treat missing or stale state, a 503, a database error, or a failed
   reconciliation as **unknown**, not as flat or healthy.
2. Stop new job admission and keep the service paused. If a future approved
   Practice setup exists, its emergency stop is an admission latch; it does not
   cancel an in-flight request or close an existing broker position.
3. Do not invoke broker close/flatten operations. Practice mutation is disabled
   in this remediation. The dashboard's flatten confirmation is mock-only and
   is not connected to an OANDA order endpoint.
4. Preserve sanitized request IDs, timestamps, health/readiness reasons, and
   append-only audit records. Do not retry an uncertain broker POST.
5. Restore database service, verify schema and data, then require fresh
   reconciliation before any separately authorized Practice action. No such
   authorization is included here.

The code and tests cover mock disconnect recovery, stale-state lockout,
emergency-stop persistence, duplicate-intent protection, unknown submission
outcomes, and paused local-paper restart. They do not establish broker behavior
or external alert delivery.

## Secret exposure

Never paste a broker token, account ID, Resend API key, owner password, session
secret, or database URL into chat, source, browser storage, logs, or test
fixtures. Store runtime credentials and alert destination addresses only in
Replit Secrets.

If a secret is exposed, revoke or rotate it with its issuer before any later
use. Rotate the session secret when its confidentiality is in doubt and require
new owner sessions. Treat rotation of the practice account identity key as an
account-scope change that requires a paused transition and fresh reconciliation.
Do not reuse a value from chat or a screenshot.

## Risk breach or failed research

Preserve the immutable experiment, report, dataset, cost assumptions, and audit
history. Keep a failed or inconclusive result visible; do not overwrite it with
a favorable rerun or claim profitability. Freeze further tuning when a holdout
has been released. Do not convert a paper result into a Practice order. Any
future account-level risk response requires current authoritative state and
separate owner approval.

## CI failure

1. Record the exact branch and commit and open the matching GitHub Actions run.
2. Inspect the first failed step and its sanitized output. Confirm whether a
   later step was skipped; do not describe skipped work as passed.
3. Reproduce the failure locally where possible, fix the cause, and rerun the
   full required gate on the new commit.
4. Do not disable a safety assertion, weaken coverage, or add a broad secret
   scan exception merely to make the run green.
5. Do not merge or deploy while any required check is failing or pending.

## Release gates and current limitations

- The S7 dashboard engineering gate passed with responsive authenticated
  browser tests and exact-head Actions.
- S8 operational evidence is limited to development/test environments. There
  is no deployed topology, production database backup, external alerting,
  separate production worker or alert monitor, owner review, or independent
  fault exercise. Resend code is disabled until the required secrets and
  explicit enable flag are configured.
- G0 remains **not passed** until the production worker/readiness/operations
  gaps and independent review are resolved. G1 and G2 remain
  **fail/inconclusive**; G3 is **not started/not authorized**; G4 is **not
  passed**; G5 is **prohibited**.
- A code or UI pass is not evidence of a profitable strategy and is not
  authorization to trade or deploy.
