# G1/G2 market-data capture

## Scope and source

- The owner selected OANDA v20 Practice historical candles for internal research
  and requested `AUD_USD` H1 plus two additional high-turnover pairs.
- The added pairs are `EUR_USD` and `USD_JPY`. BIS Table 5 reports April 2025
  average daily global OTC turnover of USD 2,033.3 billion for USD/EUR and USD
  1,372.4 billion for USD/JPY. These are global OTC figures, not OANDA account
  volume or a recommendation. The selection also matches the production plan's
  initial research universe.
- All broker requests used the fixed Practice host and GET methods. The order
  switch remained disabled and startup remained paused.
- Raw candles are held only in the private development database. No raw prices,
  account identifier, balance, token, or other broker credential is stored in
  this public repository. The reviewed OANDA Australia API license limits
  licensed material to internal use, prohibits redistribution, and reserves
  charges for use beyond the authorized scope. Terms can vary by legal entity
  or account; verify this account's agreement before expanding collection,
  exporting, or sharing derived results.

## Captured dataset evidence

The private development database contains versioned H1 MBA manifests for all
three pairs. Structural candle-integrity and gap-classification checks passed
for the revised manifests, and each clears the production plan's two-year
minimum coverage threshold. Exact counts, coverage dates, and dataset hashes
remain in private development storage and are intentionally omitted from this
public repository because the applicable market-data license may restrict
sharing of both data and derived results.

The first manifests used the weekly calendar only and flagged holiday closures
as unexplained. They remain immutable. New manifests apply documented OANDA
Christmas/New Year closure windows and classify those gaps as scheduled; they do
not fill or alter missing bars.

## Remaining G1/G2 blockers

- OANDA states that historical candle prices can use a base price group and
  differ from the account-specific live pricing group. These data therefore do
  not prove the account's executable historical spreads.
- The owner selected raw-spread-plus-commission pricing. This identifies the
  pricing model but does not verify the account's exact commission schedule or
  legal-entity-specific terms.
- OANDA Australia's public financing page exposes a rolling year of historical
  funding rates through its public table. The history is generic rather than
  account-specific and is shorter than the research datasets. The instrument
  API's current financing fields are not a substitute for a dated historical
  series. No rate values or derived account costs are published here.
- Historical slippage evidence and the exact account commission schedule have
  not been verified.
- The reproducible bounded diagnostic
  [`scripts/g1_cost_ledger_audit.py`](../../scripts/g1_cost_ledger_audit.py)
  passed an independent ledger replay on an intraday round trip per pair using
  private H1 candles and explicitly provisional costs. It uses previous-bar
  conversion observations, one-tick slippage, 2x conversion stress, and the
  OANDA Australia standard raw commission schedule. It excludes rollover
  financing, emits no market prices or P&L, and does not verify the exact
  account fee tier or account-specific spread.
- No frozen strategy run has passed G2. No untouched holdout was released, the
  minimum out-of-sample trade count is not evidenced, and no strategy is
  approved for Practice.

Accordingly, G1 and G2 remain **INCONCLUSIVE**. These datasets are research
inputs only; they do not authorize order submission or demonstrate profitability.

## References

- [BIS 2025 Triennial Central Bank Survey, Table 5](https://www.bis.org/publications/triennial-survey/rpfx25-fx-tables.xlsx)
- [OANDA API user guide: historical candle limits and query parameters](https://help.oanda.com/us/en/faqs/api-user-guide.htm)
- [OANDA v20 FAQ: historical and live pricing can differ](https://help.oanda.com/us/en/faqs/rest-v20-api-troubleshooting-guide.htm)
- [OANDA Australia pricing models](https://www.oanda.com/au-en/trading/our-pricing)
- [OANDA Australia financing costs and public historical funding table](https://www.oanda.com/au-en/trading/financing-costs)
- [OANDA Australia raw spreads and commissions price sheet](https://legal.oanda.com/?code=core_pricing_commissions_price_sheet&language=en)
- [Bounded cost-ledger diagnostic](../../scripts/g1_cost_ledger_audit.py)
- [OANDA Australia holiday trading hours](https://www.oanda.com/au-en/trading/holiday-trading-hours)
- [OANDA 2024 Christmas/New Year hours](https://www.oanda.com/eu-it/node/358974)
