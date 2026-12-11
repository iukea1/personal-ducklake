# Issuer CIK changes (gold, cik_lineage.py, maintained by scripts/derive.py)

## cik_lineage
Issuers whose SEC CIK changed while the ticker stayed (new holding company, redomicile, reorganization): each
successor CIK linked to the CIK(s) it replaced (gold; cik_lineage.py, run by scripts/derive.py right after
issuer_links, incremental). Use it where a symbol's history sits under an earlier CIK: security_master gives a
symbol only its current CIK, so share counts, EPS and facts filed before the change (XOM before 2026-07 under
0000034088, DIS before 2019-03 under 0001001039, AVGO under Broadcom Pte 0001649338 and Avago 0001441634, GOOGL/GOOG
before 2016 under Google Inc. 0001288776) are found with WHERE successor_cik = <current CIK> AND is_primary AND
status = 'active' and the predecessor's rows filed on or before valid_to. Evidence (method 'sec_succession'): the
successor filed an 8-K12B/8-K12G3 on succession_date; the predecessor filed a delisting/deregistration notice (25,
25-NSE, 15-12B, 15-12G, 15-15D) from 30 days before to 90 days after it and has no ticker in SEC's current map; and
at least 30 us-gaap USD facts (>= $1M) for periods in the 1,100 days before succession_date are identical (concept,
period, value) in both CIKs' XBRL, i.e. the successor's statements carry the predecessor's history. Method
'override': overrides/cik_lineage.csv. Chains are expanded: hops = 2 means the predecessor's own successor (via_cik)
was replaced later (Avago -> Broadcom Pte -> Broadcom Inc.). Key (successor_cik, predecessor_cik).

- successor_cik: Key part. The later CIK (10 digits); for hops > 1 the current end of the chain.
- predecessor_cik: Key part. The earlier CIK whose filings belong to the same listed equity before valid_to.
- hops: 1 = direct succession; 2+ = predecessor of a predecessor, reached along primary edges.
- via_cik: The CIK that directly replaced predecessor_cik (= successor_cik when hops = 1).
- succession_date: Date predecessor_cik stopped being the issuer: via_cik's first 8-K12B/8-K12G3 (or the override's
  date).
- valid_from: predecessor_cik's first 10-K/10-Q/20-F/40-F filing date; NULL when none in sec_filings.
- valid_to: succession_date - 1: use predecessor_cik filings dated on or before this for the symbol.
- is_primary: The predecessor whose shares carried the ticker: most matched facts and the runner-up under half of it
  (or an override add). False for minor or ambiguous predecessors (mergers of equals). Chains follow primary edges
  only.
- status: 'active', or 'suppressed' by overrides/cik_lineage.csv (ignore those rows).
- method: 'sec_succession' (evidence in the table comment) or 'override'.
- symbols: successor_cik's tickers in SEC's current map, comma-separated, dot format ('GOOG,GOOGL'); NULL when it
  has none today.
- successor_name: sec_entities.name of successor_cik.
- predecessor_name: sec_entities.name of predecessor_cik.
- facts_matched: us-gaap USD facts identical in both CIKs' XBRL (the evidence strength; 30 at least). NULL for
  overrides.
- facts_runner_up: facts_matched of via_cik's next-best predecessor candidate (0 when none).
- successor_form: via_cik's registration form ('8-K12B', '8-K12G3'); NULL for overrides.
- notice_form: predecessor_cik's notice nearest succession_date ('25-NSE', '15-12B', ...); NULL for overrides.
- notice_date: Filing date of that notice.
- note: Override note (source), for override and suppressed rows.
- source_max_retrieved_at: Watermark: newest retrieved_at among the 8-K12B and notice filings when the table was
  built (incremental runs recheck what arrived after it).
- logic_version: cik_lineage.LOGIC_VERSION that built the row; a change triggers a full rebuild.
- derived_at: When scripts/derive.py built this row (UTC).
