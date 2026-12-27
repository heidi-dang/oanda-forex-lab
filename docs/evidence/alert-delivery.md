# Safety-alert delivery follow-up

**Status: IMPLEMENTED AND LOCALLY VERIFIED — live Resend delivery remains
disabled until the owner separately enables and verifies a supervised monitor.**

## Scope and safety

- Resend is the owner-selected provider. The integration connection card was
  declined, so the app uses the provider's fixed HTTPS API through
  `RESEND_API_KEY`, `ALERTS_FROM_EMAIL`, and `ALERTS_TO_EMAIL`.
- The three required Replit Secret keys are present, but their values were not
  read. Key presence does not verify the sender or prove provider delivery.
  `ALERTS_ENABLED` remains false; no real provider request or email was made.
- The separate monitor reads only database and simulation-safety settings plus
  the Resend configuration. It rejects non-simulation, non-paused, or
  broker-submission-enabled settings and does not load OANDA, owner, or session
  credentials.
- Broker execution remains Practice-only and disabled. This work adds no broker
  calls, live mode, deployment, or `main` merge.

## Behavior implemented

- A PostgreSQL migration adds monitor heartbeat/state and a durable delivery
  outbox with unique idempotency keys, bounded states, attempt counts, and a due
  index.
- A separately run monitor takes its own PostgreSQL advisory lock, observes
  simulation-worker unavailable/recovered transitions, persists events, and
  dispatches one due event at a time.
- The Resend transport uses a fixed endpoint, a bounded timeout, `User-Agent`,
  `Idempotency-Key`, and disabled redirects. It sends no request when settings
  are missing or delivery is disabled.
- Transient errors receive at most three attempts with persisted 15-second and
  60-second retry delays. A 30-second lease allows recovery after process loss.
  Exhausted attempts stop retrying; permanent rejection is not retried.
- Provider response bodies, secret values, sender/recipient addresses, and
  exception text are not logged or returned. Only an allowlisted error code is
  exposed.
- System status and the authenticated overview show channel configuration,
  monitor freshness, delivery health, pending/failed counts, last safe error,
  and attempt/success timestamps. Alert failure does not alter worker
  readiness.
- The optional `--send-test` CLI requires explicit invocation and complete,
  enabled configuration. Automated tests stub its transport and never send an
  email.

## Local verification

- `bash scripts/verify.sh`: **PASS** — 289 passed, 10 PostgreSQL-only tests
  skipped because `TEST_POSTGRES_URL` is not configured locally, 0 failed;
  84.86% total coverage. Ruff, mypy, Python dependency audit, SQLite migration
  upgrade/downgrade drills, 44-operation OpenAPI contract, workspace and
  frontend typechecks, and frontend production build passed.
- `pnpm --filter @workspace/oanda-forex-lab run test:e2e`: **PASS** — 12
  Chromium tests, including the alert configuration/health display and
  no-broker-egress checks.
- `pnpm --filter @workspace/oanda-forex-lab run test:e2e:fullstack`: **PASS** —
  1 authenticated FastAPI browser test against temporary SQLite, including
  disabled-by-default alert status and display.
- Exact-head GitHub Actions run
  [52040656688](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52040656688)
  passed on `5cc0f2132c657b360a4cd8c9352e21e3d9555d4b`, including hosted
  PostgreSQL tests/migrations and the updated backup/restore revision check.
- The subsequent evidence-documentation commit
  `44a74219d35f2e39ea5d33c25887a7670edfb10e` also passed exact-head CI run
  [52041186248](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52041186248).
  The earlier run
  [52040268606](https://github.com/heidi-dang/oanda-forex-lab/actions/runs/52040268606)
  exposed that the restore assertion still expected migration `0013`; the
  assertion was updated to `0014_alert_delivery` before the passing run.
- Offline alert tests cover fixed-host Resend request, no redirect following,
  timeout and rejected responses, disabled and unsafe-mode guards, bounded retry
  and crash recovery, duplicate suppression, worker recovery, sanitized status,
  secret redaction, minimal configuration, and CLI behavior without provider
  calls.

## Remaining limitations

- Live provider authentication and delivery have not been tested. Secret values
  were not inspected, and sender verification has not been established.
- `ALERTS_ENABLED` remains false and no alert monitor supervisor or production
  service is configured. The API does not start the monitor.
- No production database migration or production alert test was performed.
- The dashboard's authenticated view was exercised by Playwright; the static
  preview screenshot remains on the sign-in screen because the preview browser
  has no owner session.

## Provider references

- [Resend Send Email API](https://resend.com/docs/api-reference/emails/send-email)
- [Resend idempotency keys](https://resend.com/docs/dashboard/emails/idempotency-keys)
