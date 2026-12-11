# Derived tables: rebuilt daily by scripts/derive.py (never by a pipeline stage)

## split_history
Every share-count change per symbol, rebuilt by scripts/derive.py from the APPLIED split-type rows of
lake.corporate_events (forward/reverse splits, stock dividends); the single split history that prices_adjusted,
eps_quarterly and shares_outstanding all normalize with. Recorded events (source alpaca, yfinance or override) have
ex_date snapped to the session where the raw price actually jumped (ex_date_recorded keeps the source's date).
source='inferred': an unrecorded jump that passed the price gate AND was corroborated outside price (volume scaling,
an adjusted option root, split news, a CUSIP change); down-moves need more evidence, so a crash is never smoothed
away as a split. Flagged events (no price move, weak inference, Yahoo price factors that are really spin-offs) are
not here: see corporate_events and data_issues. Grain: one row per (symbol, ex_date); several events on one day are
multiplied. ratio = new shares per old share (10 = 10-for-1, 0.05 = 1-for-20). Query the split_events view, which
reads this table.

- symbol: Ticker (part of key).
- ex_date: Session the new share basis starts: where the raw price jumped (part of key).
- ex_date_recorded: Alpaca's recorded ex_date; NULL for inferred rows. Differs from ex_date when snapped to the
  observed jump.
- action_type: 'forward_splits', 'reverse_splits' or 'stock_dividends'.
- old_rate: Old shares in the ratio.
- new_rate: New shares in the ratio.
- ratio: new_rate / old_rate: shares after per share before. Raw prices before ex_date divide by the product of
  later ratios.
- source: 'alpaca' (recorded corporate action) or 'inferred' (detected from the price series).
- observed_jump: Raw close on ex_date / previous raw close; about 1/ratio for a real split. NULL when no jump was
  found.
- process_date: When Alpaca processed the action; NULL for inferred rows.
- action_id: Source record id(s) behind the event (Alpaca action id); NULL for inferred rows.
- derived_at: When scripts/derive.py built this row (UTC).

## eps_quarterly
Quarterly diluted EPS per SEC filer, rebuilt daily by scripts/derive.py from lake.financial_facts. Grain: one row
per (issuer_cik, period_end) fiscal quarter since 2014. Point-in-time: the value as FIRST filed, with its filed_date
(do not use before filed_date). eps_reported is on the share basis at filing time; eps is converted to TODAY's share
basis (eps_reported / split_factor, using split_history after filed_date), so it divides into
prices_adjusted.close_adj. Q4 is rarely filed as a quarter: quarter_source='derived_q4' rows are fiscal-year EPS
minus Q1-Q3, computed on today's basis. Basic EPS is used where diluted is missing (concept says which). Joins
security_master on issuer_cik; symbol is one ticker for the CIK. Use the eps_ttm and valuation_daily views.

- issuer_cik: 10-digit SEC CIK (part of key).
- symbol: One ticker for the CIK (security_master); used to look up splits.
- period_start: First day of the fiscal quarter.
- period_end: Last day of the fiscal quarter (part of key).
- quarter_source: 'reported' (a 3-month fact) or 'derived_q4' (fiscal-year EPS minus Q1-Q3).
- concept: 'EarningsPerShareDiluted', or 'EarningsPerShareBasic' when diluted is missing.
- eps_reported: EPS in dollars as first filed, on the share basis at filing time; NULL for derived_q4.
- split_factor: Product of split ratios after filed_date (1 = no split since). eps = eps_reported / split_factor.
- eps: EPS in dollars on today's share basis. Sum four quarters for TTM (or use eps_ttm).
- filed_date: Date the value was first filed: the point-in-time "known at".
- form: Form of that first filing ('10-Q', '10-K', ...).
- accession_number: Accession of that first filing.
- derived_at: When scripts/derive.py built this row (UTC).

## shares_outstanding
Shares outstanding per SEC filer and filing date, rebuilt daily by scripts/derive.py. Grain: one row per
(issuer_cik, filed_date). shares_source='dei': the cover-page count (dei:EntityCommonStockSharesOutstanding, classes
summed), used when it is within 3x of the nearest us-gaap weighted-average share count filed in the prior 200 days
(or no such figure exists). Otherwise, and for filers with no undimensioned cover-page count (multi-class issuers
such as META, GOOG/GOOGL, MA), the weighted-average diluted count of the latest quarter or fiscal year first filed
that day ('weighted_diluted'; 'weighted_basic' when diluted is missing). The 3x check drops source unit errors
(CPK's cover page is 1000x too high in some 10-Qs). Weighted averages lag buybacks and issuance by up to a period.
shares is converted to TODAY's share basis (shares_reported * split_factor) so shares * prices_adjusted.close_adj is
market cap. Use the valuation_daily view.

- issuer_cik: 10-digit SEC CIK (part of key).
- symbol: One ticker for the CIK (security_master).
- filed_date: Filing date of the report (part of key).
- as_of: Cover-page date the count is as of (dei), or the end of the period the weighted average covers.
- shares_reported: Shares as reported: cover-page count with all classes summed, or the weighted-average count (see
  shares_source).
- split_factor: Product of split ratios after filed_date (1 = no split since).
- shares: Shares on today's basis: shares_reported * split_factor.
- accession_number: Accession of the filing the count comes from.
- derived_at: When scripts/derive.py built this row (UTC).
- shares_source: 'dei' (cover page), 'weighted_diluted' or 'weighted_basic' (us-gaap weighted-average shares; see
  the table comment).
