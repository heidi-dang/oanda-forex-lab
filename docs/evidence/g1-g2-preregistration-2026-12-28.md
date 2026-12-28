# G1/G2 exploratory H1 preregistration

Status: frozen before this run's result inspection  
Scope: private, owner-scoped research only; no broker orders

## Trial universe

Run exactly one registered trial for every strategy/instrument pair below:

- Instruments: `AUD_USD`, `EUR_USD`, `USD_JPY`, H1.
- Strategies: `EMA_CROSS`, `RSI_REVERT`, and `DONCHIAN`.
- Total planned trials: 9. Do not tune parameters or add trials after viewing
  results. Any changed input requires a new preregistration and counts as
  additional multiple testing.
- Strategy version: `1.0.0`; use each implementation's declared default
  parameters. The immutable experiment configuration records each normalized
  parameter hash.
- Data: the latest complete, quality-validated private Practice H1 dataset
  already stored for each instrument when experiments are registered. The
  experiment records retain exact dataset hashes and time bounds privately;
  this public document does not disclose them.
- Each experiment uses one chronological 60% train / 20% validation / 20%
  sealed holdout split, a one-bar embargo, three walk-forward windows, 100-bar
  minimum evaluation windows, 96-bar maximum holding period, 2,500-bar history
  cap, fixed bootstrap seed 0, and a 10-tick adverse gap buffer.

## Cost and risk assumptions

This is exploratory analysis, not account-calibrated G1 evidence:

- Use each candle's observed bid/ask spread.
- Use the public OANDA Australia standard commission assumption already used
  by the diagnostic runner: AUD 3.50 per 100,000 units per side.
- Apply one tick of slippage and contemporaneous prior-completed H1 conversion
  observations into AUD.
- Financing is set to zero because validated historical account financing
  terms are unavailable. Do not interpret this as zero real financing.
- Evaluate variable costs at 1.0x, 1.5x, and 2.0x; separately stress spread at
  1.5x and 2.0x, adverse conversion at 1.1x, and adverse stop gaps.
- Use the existing default risk policy with the spread filter fixed from
  training data only (maximum training spread plus four ticks). This is not an
  account-calibrated risk limit.

The full canonical configurations, data references, code/dependency hashes,
and trial counts must be persisted in owner-scoped research records before any
new result is inspected. Reports remain private in the development database.
Do not publish raw prices or per-instrument derived outcomes in this repository.

## Holdout and acceptance rules

- Do not inspect or release any holdout result in this run. A later release
  requires a frozen experiment, passing pre-holdout checks, and a recent
  owner-authorized release.
- A positive exploratory result cannot pass G1 while account-specific spread,
  commission, financing, conversion, and applicable fee evidence is missing.
- G2 remains inconclusive unless the required quality history, untouched
  holdout, non-overlapping out-of-sample trade count, positive net expectancy,
  drawdown limit, cost-stress results, dependence-aware uncertainty, and
  independent ledger checks all pass.
- Insufficient history, trades, cost evidence, or uncertainty is
  **INCONCLUSIVE**, never a pass.
- Keep startup paused, G1/G2 order gates false, and broker submissions disabled
  throughout.
