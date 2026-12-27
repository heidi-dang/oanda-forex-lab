# OANDA Forex Lab

A mobile-first forex research workspace for historical backtests, local paper
simulation, and separately gated OANDA v20 Practice experiments. **Real-money
trading is out of scope.** The default mode is simulation, startup remains
paused, and Practice order submission remains disabled unless the owner
explicitly approves all required configuration gates.

## Quick start

1. Install the workspace dependencies with `pnpm install --frozen-lockfile`.
2. Install Python 3.12 and `uv` if they are not already available.
3. Run `uv sync --locked`.
4. Run `uv run --locked pytest -q`.
5. Run `uv run --locked ruff check backend tests migrations`.
6. Run `uv run --locked mypy backend`.
7. Run `pnpm run typecheck`.
8. Run `bash scripts/verify.sh` for the complete local gate, including
   coverage, dependency audit, migration drill, and frontend build.

Start the API with `bash scripts/dev.sh` and the web artifact with the managed
`artifacts/oanda-forex-lab: web` workflow. The API is routed at `/api`; the web
application runs at `/`. Both default to safe offline status; no Practice
token, account ID, database, or owner password is needed for the configuration
unit tests.

## Runtime configuration

Copy `.env.example` only for local development. Never commit `.env` or put
credentials in frontend variables. Set production values in Replit Secrets.
Existing installs can keep `OWNER_PASSWORD_HASH` as the legacy Argon2id login
fallback. For one-time owner setup, set `OWNER_SETUP_TOKEN` in Replit Secrets
to a randomly generated value with at least 32 characters. When the database
has no owner credential row, the sign-in page asks for that token and a new
password of at least 12 characters. The server stores only an Argon2id hash in
the database, creates the owner session, and permanently closes setup after
the first successful claim. The database credential takes precedence over the
legacy hash. If `OWNER_PASSWORD_HASH` is configured, remove
`OWNER_SETUP_TOKEN` from Replit Secrets after setup. If setup token is the only
owner-auth configuration, keep it in Replit Secrets so startup validation
continues to pass; the database row still keeps setup permanently closed. Do
not share the token, password, or hash in chat. There is no public
registration or password recovery endpoint.

Safety-alert email is disabled by default. After an owner selects and authorizes
Resend, keep `RESEND_API_KEY`, `ALERTS_FROM_EMAIL`, and `ALERTS_TO_EMAIL` in
Replit Secrets, and set `ALERTS_ENABLED=true` only when delivery is approved.
The sender must be verified with Resend. Run one separately supervised
`uv run --locked python -m backend.alerts.main` process alongside the simulation
worker; the API does not start this monitor. The explicit
`uv run --locked python -m backend.alerts.main --send-test` command sends a real
verification email to the configured recipient and must be run only by the
owner after approval.

For legacy installations, generate a hash locally with
`uv run --locked python scripts/create_owner_hash.py`, then save the returned
hash in Replit Secrets as `OWNER_PASSWORD_HASH`. The utility prompts for the
password without echoing it; do not paste the password or hash into Agent chat
or source control.

`EXECUTION_MODE` accepts only `simulation` or `practice`; every process starts
paused. Unknown and live modes fail validation. Practice credentials are
optional for the app and offline tests, and are never returned by the status
API. The read-only adapter makes no startup request. Only explicit internal
calls can contact the fixed OANDA Practice REST host.

Practice database rows use `PRACTICE_ACCOUNT_HASH_KEY` to derive a stable,
non-reversible account scope; this key is independent of `SESSION_SECRET`.
Store it in Replit Secrets and keep it stable across restarts. Changing the key
or configured Practice account creates a new paused scope and pauses older
scopes; reconciliation is required before that scope can be armed.

Practice mutation remains off by default. Enabling it requires Practice mode,
owner authentication, PostgreSQL, an owner approval, an owner-confirmed
dedicated Practice account, verified client-extension compatibility, and
Practice credentials. No live host or live-order path exists. Never set these
approval gates in production without separately reviewing and approving the
Practice setup. Client extensions are correlation identifiers, not broker
idempotency; an uncertain POST becomes `UNKNOWN`, keeps its risk reservation,
and is never retried automatically.

## Database migrations

Alembic migrations create owner-session, login-throttle, market-data,
Practice-intent, transaction, reconciliation, risk-reduction, audit, and
safety-alert outbox tables. Use migrations
against a development/test database only. For Replit-managed production
PostgreSQL, apply supported schema changes through Replit's Publish database
flow rather than running DDL on application startup.

## Safety and validation

- `AGENTS.md` contains the non-negotiable safety rules.
- `production_plan.md` contains the architecture, all phases, and release gates.
- `IMPLEMENTATION_STATUS.md` records actual commands and gate outcomes.
- `FINAL_ACCEPTANCE.md` maps each remediation finding to evidence and remaining
  release limitations.
- `docs/OPERATIONS_RUNBOOK.md` records development-only operations, recovery,
  and current production limitations.
- `docs/evidence/alert-delivery.md` records the disabled-by-default Resend
  implementation, offline verification, and live-delivery limitations.
- `docs/OANDA_READ_ONLY_ADAPTER.md` records Practice-only adapter boundaries
  and the official contract references consulted for Phase 1.
- `docs/OANDA_PRACTICE_EXECUTION.md` records Phase 4 order, recovery, and
  reconciliation invariants.
- Default tests are offline and do not call any broker endpoint.
- The broker transports are Practice-only; mutation uses a fixed Practice
  origin and is separately gated, audited, and disabled by default.
- Phase 1 fixtures are labeled synthetic and never represent observed prices.

This software is research tooling, not financial advice or evidence of
profitability. Historical and Practice results do not predict live performance.
