# OANDA Forex Lab — agent rules

This file is the implementation contract for every contributor to this project.
`production_plan.md` is the complete product and security specification.

## Safety rules

- This application is for historical research, local paper simulation, and
  OANDA Practice only. Never add a live broker adapter, live mode, deposit, or
  withdrawal behavior.
- Start in `PAUSED`. The default execution mode is `simulation`; broker order
  submission is disabled unless a later, separately gated phase implements and
  validates Practice-only execution.
- Never request broker credentials in chat, put them in source, browser
  bundles, logs, test fixtures, API responses, screenshots, or commits. Use
  Replit Secrets when credentials are eventually needed.
- Until the Practice adapter is implemented and its gates pass, do not make
  outbound broker requests. Tests must be offline by default.
- Strategies may produce intents only. Risk checks and reconciliation must
  remain independent gates before any future Practice mutation.
- Reject live modes and arbitrary broker hosts. Fail closed on missing
  configuration, database or safety dependencies.
- Never fabricate market data, fills, balances, performance, or profitability.
  Synthetic values must be clearly labeled.
- Do not publish, spend on deployment, enter credentials, or enable Practice
  order execution without owner approval.

## Change and verification rules

- Implement the phases in `production_plan.md` sequentially. Do not start a
  later phase until the current phase's acceptance gate passes.
- Before each phase, state its scope and dependencies. After each phase, run
  lint, typecheck, and tests; record exact commands and outcomes in
  `IMPLEMENTATION_STATUS.md`.
- Never claim a test passed unless it ran successfully. Never weaken safety
  assertions to make a gate pass.
- Use typed contracts, deterministic offline fixtures, pinned dependencies,
  lockfiles, and migrations. Keep secrets out of committed files.
- Preserve failed and inconclusive research results.

