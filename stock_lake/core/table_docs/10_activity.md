# Classified activity (gold, activity.py, maintained incrementally by scripts/derive.py)

## insider_activity
SEC Form 3/4/5 non-derivative transaction lines from lake.silver.insider_transactions, classified (gold,
activity.py, updated incrementally on every scripts/derive.py run). Grain: one row per line; key (accession_number,
transaction_index), the same rows as silver (security_kind = 'non_derivative'). class from transaction_code: P
open_market_buy, S open_market_sell, A grant_award, M/X option_exercise, F tax_withholding, G gift, everything else
other. AMENDMENTS: a 4/A or a Form 5 repeats lines of an earlier filing under a new accession; is_duplicate marks
the repeats (identical issuer, owner, date, code, shares, price, A/D and ownership in another accession that has at
least as many such lines; ties go to the earlier accession year, then accession number), so WHERE NOT is_duplicate
counts each trade once. ticker: the CIK's symbol (lake.issuer_links) whose price history covers transaction_date
(+-30 days), common stock first, then the most traded, i.e. the prices symbol to join on; NULL when the CIK has no
link (private companies, funds; ~ a third of lines). Point in time: transaction_date is the trade date, the market
learns of it at the filing (up to 2 business days later for a Form 4; join sec_filings on accession_number for
filing_date). COVERAGE LAGS: the table is loaded mostly from SEC's quarterly Form 345 bulk files, so the latest
quarter can be missing or thin until the next file lands (transaction_date tops out at the filing quarter's end).
Use for insider buying/selling signals: WHERE class = 'open_market_buy' AND NOT is_duplicate AND NOT is_tiny.

- accession_number: Key part. SEC accession number of the filing (0000320193-26-000026); joins sec_filings.
- transaction_index: Key part. Position of the line in the filing (document order).
- issuer_cik: 10-digit SEC CIK of the company whose stock was traded.
- ticker: Symbol the company's stock traded under around transaction_date (see the table comment); NULL when the CIK
  has no issuer_links symbol.
- ticker_method: issuer_links.method of that symbol: 'sec_current', 'sec_tickers' or 'name_match'; NULL with ticker.
- reporting_owner_cik: CIK of the insider (first owner on multi-owner filings).
- transaction_date: Trade date as reported (the filing reaches the market up to 2 business days later).
- transaction_code: SEC code as filed: P, S, A, M, X, F, G, D, J, C, ... (see silver.insider_transactions).
- class: 'open_market_buy' (P), 'open_market_sell' (S), 'grant_award' (A), 'option_exercise' (M, X),
  'tax_withholding' (F), 'gift' (G), 'other'. From the code alone: a few thousand P lines are marked disposed (D);
  check acquired_disposed.
- shares: Shares in the line (fractional allowed).
- price_per_share: Dollars per share as filed; 0 or NULL for grants, gifts and many awards.
- value_usd: shares * price_per_share, dollars; NULL when no positive price was filed. Lines above ~$500M are
  data-entry errors in the source.
- security_kind: Always 'non_derivative' (common stock and similar).
- acquired_disposed: 'A' acquired or 'D' disposed.
- ownership_type: 'D' direct or 'I' indirect (trust, family, fund).
- is_duplicate: True for a line that repeats an identical line of another accession (amendment or re-filing);
  exclude to count each trade once.
- is_future_dated: True when transaction_date is after the ET date the row was retrieved (a filer's typo; silver
  already rejects dates more than a month out).
- is_tiny: True when value_usd < $10,000; NULL when value_usd is NULL.
- source_retrieved_at: silver.insider_transactions.retrieved_at of the line: when it arrived. The incremental
  watermark.
- logic_version: @ACT_VERSION
- derived_at: @ACT_DERIVED

## analyst_actions
Yahoo analyst rating changes from lake.silver.analyst_rating_changes, classified (gold, activity.py, updated
incrementally on every scripts/derive.py run). Grain: one row per (symbol, graded_at, firm), the silver key. action:
'upgrade' (Yahoo up), 'downgrade' (down), 'initiate' (init), 'target_only' (main/reit where the price target moved),
'maintain' (main/reit otherwise), 'other' (any other Yahoo action). Grades are mapped onto a 5-level scale
(strong_sell 1, sell 2, hold 3, buy 4, strong_buy 5): Buy/Overweight/Outperform/Positive/Accumulate/Add -> buy;
Neutral/Hold/Equal-Weight/Market Perform/In-Line/Sector Weight/Peer Perform -> hold;
Underweight/Underperform/Sell/Reduce/Negative/Trim -> sell; Strong Buy/Top Pick/Conviction Buy -> strong_buy; Strong
Sell -> strong_sell; activity.GRADE_SCALE has the full list, and unlisted wording ('Not Rated', 'Developing') stays
NULL. History is Yahoo's per-symbol list fetched once per symbol, denser in later years (~11k rows in 2012, ~60k a
year since 2024). Point in time: graded_at. current_symbol is the ticker the company uses today (Yahoo files a
renamed company's whole history under its ticker at fetch time).

- symbol: Key part. Ticker the history was fetched under (Yahoo, current at fetch time).
- graded_at: Key part. When the rating changed (UTC): the point-in-time known-at.
- firm: Key part. Broker; '' when Yahoo has none.
- current_symbol: Ticker that security uses today: symbol mapped through ticker_history on the fetch date; equals
  symbol unless the company was renamed after the fetch.
- action: 'upgrade', 'downgrade', 'initiate', 'maintain', 'target_only' (rating kept, price target moved) or
  'other'.
- source_action: Yahoo's action as received: 'up', 'down', 'init', 'main', 'reit'.
- price_target_action: Yahoo's price-target wording: 'Raises', 'Lowers', 'Announces', 'Maintains', 'Removes',
  'Adjusts' or NULL.
- from_grade: Previous rating in the broker's wording, as received (NULL on most initiations).
- to_grade: New rating in the broker's wording, as received.
- from_rating: from_grade on the 5-level scale: 'strong_sell', 'sell', 'hold', 'buy', 'strong_buy'; NULL when
  unmapped or missing.
- to_rating: to_grade on the 5-level scale; NULL when unmapped or missing.
- from_score: from_rating as 1 (strong_sell) .. 5 (strong_buy).
- to_score: to_rating as 1 (strong_sell) .. 5 (strong_buy).
- grade_change: to_score - from_score: > 0 better, < 0 worse; NULL when either side is unmapped. A broker scale
  change (Outperform -> Market Outperform) is 0.
- price_target: New price target, dollars; NULL when not given.
- prior_price_target: Previous price target, dollars; NULL when not given.
- pt_change_pct: price_target / prior_price_target - 1, a FRACTION (0.10 = +10%); NULL unless both are > 0.
- source_retrieved_at: silver.analyst_rating_changes.retrieved_at: when the row arrived. The incremental watermark.
- logic_version: @ACT_VERSION
- derived_at: @ACT_DERIVED

## news_mentions_daily
Alpaca news mentions per ticker per session, from lake.news_symbols (gold, activity.py, updated incrementally on
every scripts/derive.py run). Grain: one row per (session_date, ticker) with at least one article; key
(session_date, ticker). ticker is news_symbols.current_symbol (renames joined: FB and META news both count for META,
an article tagged both counts once); session_date is the first session whose close is at or after the article (news
after the close counts for the next session), so a decision at a session's close may use rows with session_date <=
that session. articles counts every article; broadcast_articles those tagging more than 10 tickers (market wraps,
'stocks moving' lists), so articles - broadcast_articles is the company-specific count. Market-wide articles with no
tickers are not counted. 2015-01-01 onward. Much faster than aggregating news_symbols (~16 s): use it for
news-volume features and attention z-scores.

- session_date: Key part. Session the articles count for (news_symbols.session_date).
- ticker: Key part. news_symbols.current_symbol: the ticker the company uses today.
- articles: Distinct articles tagging the ticker for that session, broadcast ones included.
- broadcast_articles: Of those, articles tagging more than 10 tickers (wraps and lists); subtract for
  company-specific news.
- first_created_at: Earliest article publication time in the group (UTC).
- last_created_at: Latest article publication time in the group (UTC); the source max created_at.
- source_max_updated_at: Latest news.updated_at among the articles (last edit).
- source_max_retrieved_at: Latest news.retrieved_at among the articles: when the group last got data. The
  incremental watermark is its max.
- logic_version: @ACT_VERSION
- derived_at: @ACT_DERIVED
