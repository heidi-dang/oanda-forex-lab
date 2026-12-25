# OANDA Practice execution, recovery, and reconciliation

## Safety boundary

Phase 4 adds a fixed-host POST-only transport for OANDA Practice. It does not
add a live endpoint, live mode, or a broker close/cancel route. Risk-reduction
preview and confirmation are separate; the confirmation transport is test-only
and no production mock transport is configured. The order transport is not
constructed unless broker submission is explicitly enabled, and enabling it
also requires Practice mode, owner authentication, PostgreSQL, owner approval,
a dedicated Practice account, verified client-extension support, Practice
credentials, and a stable account-hash key. All settings default to disabled.
The application and automated tests do not require broker credentials.

Owner controls require an authenticated session and same-origin CSRF token.
Arming additionally requires recent authentication, the exact `ARM PRACTICE`
confirmation, and a clean account reconciliation no older than 15 seconds.
Startup always pauses the engine. Startup never arms it.

## Order contract

The only mutation is `POST /v3/accounts/{accountID}/orders` at the fixed
`https://api-fxpractice.oanda.com` host. It sends a MARKET order with FOK,
`positionFill=OPEN_ONLY`, a GTC `stopLossOnFill`, and a deterministic client
extension correlation ID. It also sends an adverse `priceBound`; the risk
service requires an explicit positive adverse-price delta, rounds that bound
conservatively to instrument precision, and re-evaluates sizing and stop
distance at the bound before it persists the reservation. Pass this delta
separately from per-unit fees and other cost assumptions. Redirects are
disabled, environment proxies are ignored, TLS verification is enabled, and
the POST is never retried.

Client extensions correlate local intent with broker events; they are not
broker-side idempotency keys. The service commits the intent and risk
reservation before the POST. A timeout, transport error, server error,
throttling response, malformed response, or unverifiable correlation records
`UNKNOWN`, faults the engine, and retains the reservation. It does not retry.
Definite broker rejection also pauses the engine until reconciliation.

## Durable state and recovery

Intent state transitions live in `backend/execution/state.py` and are checked
before database writes. A PostgreSQL advisory lock serializes risk evaluation,
reservation, and submission across application processes. SQLite's process
lock is available only to offline tests.

Startup converts a persisted `submitting` order or reduction to `UNKNOWN` and
blocks an intent still at `reserved`. Recovery is scoped to the active account
and never sends an order or reduction. An open order can resolve an unknown
order intent only when its client extension maps to that intent.
Any unattributed order, trade, or exposure faults reconciliation and blocks
arming.

OANDA transaction identifiers are numeric strings. Pages are checked for unique
increasing identifiers and cursor progression, but IDs are not assumed
contiguous. Each page comes from
`GET /v3/accounts/{accountID}/transactions/sinceid?id={cursor}`. The service
stores transaction IDs uniquely per account hash and stores the next cursor
only in the same commit that records all page events and a matching account
snapshot. Unsupported account events, gaps in modeled activity, and malformed
or regressing cursors prevent a clean checkpoint.

Filled trades must identify their `stopLossOrderID`, and that ID must refer to
a pending `STOP_LOSS` order in the account snapshot. Missing protection,
transaction-account mismatch, unstable snapshots, unknown submissions, or
any difference between local projections and broker orders, trades, or net
positions latches a fault. A fresh clean reconciliation is required before an
owner can arm again.

Raw account IDs are used only for in-memory equality checks. Persistent
intents, transactions, trades, reconciliations, controls, and Practice audit
events use an HMAC account hash derived from `PRACTICE_ACCOUNT_HASH_KEY`,
independent of `SESSION_SECRET`; raw broker transaction payloads omit
`accountID`. The stable key is stored in Replit Secrets and must stay stable
across restarts. An account or key change creates a separate paused scope and
pauses older scopes. Ambiguous legacy control state remains quarantined with
its old cursor preserved; a new account scope never inherits that cursor.
Activity and audit APIs filter by the active account scope. API responses do
not include broker credentials or account IDs.

## Owner controls

- `GET /api/v1/engine/status` reads the authenticated engine state.
- `POST /api/v1/engine/reconcile` records a reconciliation and does not arm.
- `POST /api/v1/engine/arm` requires recent authentication and explicit text
  confirmation.
- `POST /api/v1/engine/pause` persists a pause.
- `POST /api/v1/engine/emergency-stop` persists a fault latch.
- `POST /api/v1/engine/risk-reductions/preview` returns a 90-second,
  account-scoped cancel/close/flatten plan from reconciled, paused projections.
- `POST /api/v1/engine/risk-reductions/confirm` requires recent authentication,
  the exact preview confirmation, and the same account scope. It is idempotent;
  changed targets expire the preview. Only an injected test transport can
  confirm a mutation. Partial or unknown test results fault the engine and are
  never retried.

Control actions are audited with generated request IDs and redacted context.
No endpoint accepts a broker host, token, account ID, arbitrary order payload,
or live-mode selector.

## Official references

- [OANDA order endpoints](https://developer.oanda.com/rest-live-v20/order-ep/)
  — create-order request and response transactions.
- [OANDA order definitions](https://developer.oanda.com/rest-live-v20/order-df/)
  — MARKET orders, FOK, position fill, stop-loss-on-fill, and client extensions.
- [OANDA transaction endpoints](https://developer.oanda.com/rest-live-v20/transaction-ep/)
  — transaction history and the `sinceid` cursor query.
- [OANDA transaction definitions](https://developer.oanda.com/rest-live-v20/transaction-df/)
  — order creation, fill, cancellation, and trade lifecycle transactions.
- [OANDA account endpoints](https://developer.oanda.com/rest-live-v20/account-ep/)
  — account snapshots and account changes.
- [OANDA trade definitions](https://developer.oanda.com/rest-live-v20/trade-df/)
  — trade state and protective order identifiers.

## Offline acceptance

Automated tests use synthetic schemas and HTTPX mock transports. They assert
that the only mutation request targets the fixed Practice host, make exactly
one request, and inject timeouts, rejections, malformed acknowledgements,
account mismatches, transaction replay, unstable cursors, concurrent sends,
recovery, and missing attribution. No test contacts OANDA.
