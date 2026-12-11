# Option contracts across splits (gold, option_successors.py, called from scripts/derive.py)

## option_split_successors
Every option contract listed before a split, mapped to the contract it became (gold; rebuilt in full by
scripts/derive.py after split_history, module option_successors.py). Use it to carry an option position across a
split instead of re-deriving OCC's adjustment: an open position of N old_contract after old_last_session becomes N *
qty_multiplier new_contract from ex_date, each worth contract_multiplier dollars per 1.00 of premium. Splits:
applied split_history rows (ratio <> 1, forward, reverse, stock dividends) with ex_date after 2024-02-01, for
tickers whose standard OCC root (ticker without the dot, BRK.B -> BRKB) has option bars. Old contracts: that root's
contracts with a bar in the 45 calendar days before ex_date and expiring on or after it (adjusted-root contracts
from earlier events are not mapped). method: 'relisted' = whole forward split (2:1, 10:1): same root, strike /
ratio, contracts x ratio, deliverable 100 (NVDA240719P01000000 -> NVDA240719P00100000 on 2024-06-10).
'adjusted_root' = a new root (root + digit, APG1), same number of contracts, deliverable 100 x ratio shares; strike
/ ratio with multiplier 100 x ratio for 3:2 splits and stock dividends, strike kept with multiplier 100 for reverse
splits and share exchanges. 'unadjusted' = ratio within 1/1.2..1.2, no adjusted root appeared and the old symbol
kept trading (small elective stock dividends: SCCO, PHG): the contract is unchanged. 'none' = no successor traded
within 45 days of ex_date; new_contract is still the OCC-rule symbol for whole forward splits, NULL otherwise. The
successor must first trade within 45 days of ex_date. TRAP: after a split the OLD symbol can trade again as a
different contract (2:1: the old 100 strike's symbol is reused; reverse splits list new standard contracts with old
strikes), so never read old_contract's bars on or after ex_date as the same position. Key (old_contract, ex_date): a
long-dated contract can span several splits (SCCO's quarterly stock dividends).

- ticker: Stock symbol that split (split_history.symbol).
- root: Standard OCC root of the old contracts (ticker without the dot: 'BRKB').
- ex_date: Key part. split_history.ex_date: first session on the new share basis.
- ratio: New shares per old share (split_history.ratio): 10 = 10-for-1, 0.1 = 1-for-10, 1.05 = 5% stock dividend.
- split_source: split_history.source: 'alpaca', 'yfinance', 'override' or 'inferred'.
- old_contract: Key part. OCC symbol of the contract before the split.
- expiration: Expiration of both old and new contract (a split never changes it).
- kind: 'C' or 'P'.
- old_strike: Strike of the old contract, dollars.
- old_last_session: Last bar of old_contract before ex_date (in the 45-day window): where a pre-split position's
  mark ends.
- method: 'relisted', 'adjusted_root', 'unadjusted' or 'none' (see the table comment).
- new_contract: OCC symbol of the successor. 'unadjusted': old_contract itself. 'none': the OCC-rule symbol (root,
  strike / ratio) for whole forward splits, else NULL.
- new_root: Root of new_contract: the same root ('relisted', 'unadjusted') or the adjusted root ('APG1').
- new_strike: Strike of new_contract, dollars (old_strike / ratio rounded by OCC, or old_strike).
- qty_multiplier: New contracts per old contract: ratio for 'relisted' (and whole-split 'none'), 1 for
  'adjusted_root' and 'unadjusted', NULL when unknown.
- deliverable_shares: Shares delivered per new contract on exercise: 100, or 100 x ratio for adjusted roots
  (fractional shares are settled in cash by OCC).
- contract_multiplier: Dollars per 1.00 of premium of new_contract: 100, or 100 x ratio for adjusted roots whose
  strike was divided (APG1: 150). Position value = contracts * qty_multiplier * close * contract_multiplier.
- new_first_session: First bar of new_contract on or after ex_date (within 45 days); NULL for method none.
- derived_at: When scripts/derive.py built the row (UTC).
