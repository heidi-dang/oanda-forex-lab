# OANDA v20 Practice read-only adapter

## Scope

Phase 1 permits explicitly invoked, server-side GET requests to the fixed
Practice REST origin `https://api-fxpractice.oanda.com`. The adapter does not
accept a host, does not follow redirects, ignores proxy environment variables,
uses TLS verification, and does not expose order, cancel, or close methods.
There is no startup network request. Tests use only an HTTPX mock transport.

The adapter requires `EXECUTION_MODE=practice`, an OANDA Practice token, and a
configured Practice account ID. It verifies the exact account ID returned by
`GET /v3/accounts` before requesting account-scoped snapshot or instrument
metadata. The token and account ID remain server-side. Error messages do not
include response bodies, request headers, or account identifiers.
This Phase 1 adapter does not implement streaming, order submission, order
cancellation, trade closure, or any other broker mutation. Phase 4's separate
POST-only transport is documented in
[`OANDA_PRACTICE_EXECUTION.md`](OANDA_PRACTICE_EXECUTION.md).

## Data contracts and limits

- Initial series: `EUR_USD`, `AUD_USD`, and `USD_JPY`; timeframes `M15` and
  `H1`.
- Candle requests ask for bid, ask, and midpoint components (`price=MBA`), are
  bounded to 1–1,000 bars per call, and pin daily alignment to UTC.
- Parsed prices use `Decimal`; timestamps normalize to UTC; incomplete candles
  are retained with `complete=false` and are not silently promoted.
- Candle rows deduplicate by instrument, timeframe, candle start, source, and
  alignment timezone. Each normalized batch gets a stable SHA-256 manifest.
- The pooled client is limited to one connection and five REST requests per
  second. Only safe GET requests receive up to two bounded retries for network
  errors, HTTP 429, or server errors.
- No account identifier, token, or raw broker response is returned by the
  public status API.

## Official documentation consulted

Checked 24 December 2026:

- [OANDA v20 account endpoints](https://developer.oanda.com/rest-live-v20/account-ep/)
  — account list, account snapshot, and instrument metadata response envelopes.
- [OANDA account definitions](https://developer.oanda.com/rest-live-v20/account-df/)
  — account identifier structure.
- [OANDA instrument definitions](https://developer.oanda.com/rest-live-v20/instrument-df/)
  — candle time, bid/ask/mid components, volume, and completeness.
- [OANDA primitives](https://developer.oanda.com/rest-live-v20/primitives-df/)
  — `M`, `B`, and `A` candle price component flags.
- [OANDA development guide](https://developer.oanda.com/rest-live-v20/development-guide/)
  — fixed Practice REST host, REST rate limit, and connection guidance.
- [OANDA instrument endpoints](https://developer.oanda.com/rest-live-v20/instrument-ep/)
  — candle endpoint reference. Automated text retrieval returned a 404 for this
  page during implementation; its endpoint and request shape are cross-checked
  against the official search index and the documented instrument definitions.

The API documentation describes a higher request ceiling than this app uses.
The 1,000-bar page size and five-requests-per-second application budget are
conservative client limits, not OANDA guarantees.

## Acceptance

The Phase 1 gate uses synthetic, schema-shaped fixtures through HTTPX's
in-process mock transport. It proves the request method, fixed HTTPS host,
Practice account matching, response validation, UTC/Decimal normalization,
idempotent candle persistence, bounded safe retries, and redirect rejection.
No network connection to any OANDA host is part of automated tests.
