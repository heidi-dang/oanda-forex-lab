# OANDA Practice account connectivity check

- The user authorized a read-only connectivity check after supplying credentials
  through Replit Secrets.
- The existing `PracticeReadOnlyClient` used its fixed OANDA Practice HTTPS
  origin, TLS verification, disabled redirects, and a GET-only account-list
  request. The configured Practice account was authorized successfully.
- The check ran in a one-off process with `execution_mode="practice"`,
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
- This check confirms read-only Practice account authorization only. It does
  not verify order submission, production operations, or live-trading behavior;
  broker submissions remain disabled and the app remains simulation-only by
  default.
