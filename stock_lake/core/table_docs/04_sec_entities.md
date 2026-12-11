# SEC entities and symbol -> CIK links (delisted names)

## sec_entities
Every SEC EDGAR entity (company, fund or person) from the main CIK##########.json files of the nightly
submissions.zip (stage sec_entities, bulk.py). Grain: one row per CIK; key issuer_cik. ~992k rows; most are people
and funds that never file a 10-K. A snapshot as of the zip date: name is today's EDGAR name, former_names keeps
earlier names with their date ranges, and tickers/exchanges are what SEC lists TODAY (empty for nearly every
delisted company). Use it to find the CIK of a company that no longer trades; scripts/derive.py does that in
issuer_links. Joins: issuer_cik = sec_filings, financial_facts, insider_transactions, issuer_ticker_map.

- issuer_cik: Key. 10-digit zero-padded SEC CIK.
- name: Current EDGAR conformed name, upper case as filed ('AVALONBAY COMMUNITIES INC'); may end in a state tag like
  '/DE/'.
- former_names: JSON list of {"name", "from", "to"} (dates YYYY-MM-DD), newest first; NULL when the entity never
  changed name. Read with from_json or json_extract.
- tickers: Comma-separated tickers SEC lists today, SEC format with a dash for classes (BRK-B); NULL for most
  delisted companies and all people.
- exchanges: Comma-separated exchanges in the same order as tickers ('Nasdaq', 'NYSE', 'OTC'); NULL when none.
- sic: 4-digit Standard Industrial Classification code as text ('6798' = REIT); NULL for people and some funds.
- retrieved_at: @LOAD

## issuer_links
Symbol -> SEC CIK, rebuilt daily by scripts/derive.py. security_master.issuer_cik falls back to it when SEC's
current ticker map lacks the symbol (delisted, renamed and unlisted stocks), so eps_quarterly, shares_outstanding
and valuation_daily cover those names too. Grain: one row per symbol; key symbol. method, in priority order:
'sec_current' (issuer_ticker_map), 'sec_tickers' (symbol listed in sec_entities.tickers), 'name_match' (the
normalized Alpaca name, upper case with punctuation and INC/CORP/CO/LTD/PLC/HOLDINGS/THE/CLASS A/COMMON STOCK-style
words removed, equals a normalized SEC current or former name, AND the CIK filed a 10-K/10-Q/20-F/40-F between one
year before the symbol's first price and one year after its last). When several CIKs qualify, the one with a
delisting notice (25, 25-NSE, 15-12B, 15-12G) within 120 days of the last price wins; otherwise the symbol stays
unlinked. confidence: 'high' for sec_current, sec_tickers and notice-confirmed name matches, 'medium' for other name
matches. Only symbols with a name in securities and bars in prices can be name-matched.

- symbol: Key. Alpaca ticker (BRK.B).
- issuer_cik: 10-digit SEC CIK the symbol is linked to.
- method: 'sec_current', 'sec_tickers' or 'name_match' (see the table comment).
- confidence: 'high' or 'medium' (name match without a delisting notice to confirm it).
- matched_name: SEC name the link rests on: issuer_ticker_map.company_name, sec_entities.name, or the current/former
  name that matched.
- derived_at: When scripts/derive.py built this row (UTC).
