# 0011 · 🔬 Every study ends in a decision, and "no" is a fine answer

**Status:** accepted · **Date:** 2026-12-05 (#74, method in [docs/RESEARCH.md](../RESEARCH.md))

## Context

With a backtester and years of data it is easy to search until something looks good. Short-option strategies are
especially flattering: a book that sits mostly in T-bills shows a high Sharpe ratio with no option edge at all.

## Decision

Every study follows the same protocol:

- Write the question, **the decision it feeds**, and the selection criterion before any run.
- Fix a train window and a **held-out** window no earlier study used; run the chosen rule on the holdout once.
- Count every variant tried. Compare against a same-stock random-date **placebo**, not zero.
- Rank on Sharpe net of the T-bill (`sharpe_excess`) and look at the options' own P&L.
- Date events by when the market could know (filing date, not trade date); handle survivorship and delisting returns.
- Make it rerunnable: code in `research/<study>/`, read-only lake access, a README with a "Rerun" line.

## Consequences

Most studies said no, and that changed what got built:

- **Short-put robustness:** half the best rule's return was T-bill interest; the pick fell from a train Sharpe of
  1.94 to −0.03 out of sample. Optlab now reports `sharpe_excess` and `options_pnl` by default.
- **IV filters, regime signals, bond stress:** noise out of sample, so those columns stay informational and no
  guard rail was added.
- **SPX put income at $1M:** "unlikely" at every delta. Plan on about $5–6k a month per $1M, not $10k.
- **AI-infrastructure credit:** yes, options track balance-sheet risk (Spearman ρ 0.457, p 0.003), which became a
  sizing guard rail.

Full table: [docs/RESEARCH.md](../RESEARCH.md#studies).
