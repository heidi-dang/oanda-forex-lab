---
name: Simulation cost ledger arithmetic
description: Decimal operation ordering for independent simulation cost reconciliation.
---

When simulation fill costs are independently replayed with exact Decimal equality, keep multiplication order identical in both calculations for slippage, gap, and spread costs.

**Why:** Decimal context can round intermediate products. Algebraically equivalent regrouping under variable cost and conversion stress can create tiny ledger differences.

**How to apply:** Preserve the replay's multiplication sequence when changing cost or conversion math, and test stressed rates and cost scenarios rather than only factor-1 fixtures.
