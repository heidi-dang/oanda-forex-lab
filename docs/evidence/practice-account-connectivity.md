# OANDA Practice account connectivity check

- The user authorized a read-only connectivity check after supplying credentials
  through Replit Secrets.
- The existing `PracticeReadOnlyClient` used its fixed OANDA Practice HTTPS
  origin, TLS verification, disabled redirects, and a GET-only account-list
  request. The configured Practice account was authorized successfully.
- The initial authorization check ran in a one-off process with `execution_mode="practice"`,
  `trading_startup_state="paused"`, and
  `broker_order_submission_enabled=false`. It did not change persistent app
  settings.
- The first account identifier failed local format validation before any
  network request. The corrected identifier was supplied through the secure
  Secrets flow; the follow-up GET succeeded.
- No token, account identifier, account summary, balance, or API response body
  was printed or retained. No order or other broker mutation was sent.
- The test process loaded credentials only from Replit Secrets and did not read
  the chat message. Rotate the chat-exposed token if it matches the stored
  secret.
- The owner later authorized enabling the development-only Practice order
  capability and confirmed the account is dedicated to this application. A
  second GET of the configured account detail confirmed no `mt4AccountID` was
  present; the ID and response body were not printed or retained.
- OANDA documents that `mt4AccountID` is present only for MT4-associated
  accounts and prohibits `clientExtensions` on those accounts:
  https://developer.oanda.com/rest-live-v20/account-df/
  https://developer.oanda.com/rest-live-v20/order-df/
- Development Replit Secrets now include the owner password hash and stable
  account-identity key; their values were not read, printed, or committed.
  Development PostgreSQL was upgraded from `0002_market_data` to
  `0014_alert_delivery`, and the API was restarted.
- Development configuration is now `execution_mode="practice"`,
  `trading_startup_state="paused"`, and
  `broker_order_submission_enabled=false`. The owner then selected completing
  G1/G2 before strategy-generated orders, so Practice remains read-only and
  paused. `/api/v1/health/ready` returned HTTP 200 with `ready=true`,
  `state=paused`, and no reasons.
- Later user-authorized GET-only requests verified the three initial research
  instruments and retrieved the historical candles summarized in
  [`g1-g2-market-data.md`](g1-g2-market-data.md). No broker mutation or order
  request was made.
- The offline verification command passed with broker submission explicitly
  disabled in its test process: 298 tests passed, 11 PostgreSQL integration
  cases were skipped because no test PostgreSQL URL was supplied, and two
  deprecation warnings were reported. Frontend typechecks and build passed.
- After the backward-pagination and holiday-calendar fixes, the full verification
  command passed again: 303 passed, 11 PostgreSQL integration tests skipped,
  two deprecation warnings, with frontend typechecks/build and dependency
  security checks passing. PostgreSQL integration tests run in hosted CI.
- The development Practice order switch is off. No broker POST or Practice
  order was sent. The app has no user-facing/API order-intent creation
  or dispatch route, so a demo order cannot yet be initiated from the app.
  Actual order submission, G3 forward validation, production operations,
  deployment, and live trading remain unverified or prohibited as documented.
