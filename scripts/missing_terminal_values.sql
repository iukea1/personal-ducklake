-- Read-only: former large caps that stopped trading with no terminal value in lake.delisting_returns, so a backtest
-- holding them sells at the last close. "Large" = market cap >= $10B (valuation_daily) or 30-day average dollar
-- volume >= $150M (names valuation_daily has no cap for: ADRs, changed CIKs) over the last 30 days they traded; caps over
-- 5000x that volume are share-count errors and don't count. Preferreds, when-issued lines, rights, units and ETNs are out.
-- Renamed symbols (prices moved to the new ticker) and symbols still trading in the last 20 days are left out.
-- Add the terminal event in overrides/corporate_events.csv only when the deal terms are certain (docs/ETL.md 9.9).
--   .venv/bin/python <lakecli.py> -f scripts/missing_terminal_values.sql
WITH sm AS (
  SELECT symbol, name, issuer_cik, quote_type, last_price_date, delisting_reason, acquirer_symbol
  FROM lake.security_master
  WHERE last_price_date < current_date - 20 AND renamed_to IS NULL AND coalesce(quote_type, '') NOT IN ('ETF', 'MUTUALFUND')
    AND NOT regexp_matches(symbol, '\.(PR|W|RT|U$)')                     -- preferreds, when-issued, rights, units
    AND NOT regexp_matches(coalesce(name, ''), '\bETNs?\b|Depositary Shares, each representing a 1/', 'i')),
tail AS (  -- the last 30 calendar days of trading
  SELECT p.symbol, avg(p.close * p.volume) AS adv, arg_max(p.close, p.trade_date) AS last_close
  FROM lake.silver.prices p JOIN sm USING (symbol)
  WHERE p.adjustment = 'raw' AND p.feed = 'sip' AND p.trade_date > sm.last_price_date - 30
  GROUP BY 1),
cap AS (
  SELECT v.symbol, max(v.market_cap) AS market_cap
  FROM lake.valuation_daily v JOIN sm USING (symbol)
  WHERE v.trade_date > sm.last_price_date - 30 AND v.trade_date <= sm.last_price_date
  GROUP BY 1),
dr AS (SELECT symbol, kind, terminal_value, status FROM lake.delisting_returns)
SELECT sm.symbol, sm.name, sm.last_price_date, round(tail.last_close, 2) AS last_close,
  round(cap.market_cap / 1e9, 1) AS cap_bn, round(tail.adv / 1e6) AS adv_m,
  sm.delisting_reason AS alpaca_reason, sm.acquirer_symbol, dr.kind AS lake_kind, dr.status AS lake_status
FROM sm JOIN tail USING (symbol)
LEFT JOIN cap USING (symbol)
LEFT JOIN dr USING (symbol)
WHERE ((cap.market_cap >= 10e9 AND cap.market_cap < 5000 * tail.adv) OR tail.adv >= 150e6)  -- cap/ADV sanity as universe.py
  AND (dr.symbol IS NULL OR dr.terminal_value IS NULL OR dr.status <> 'applied')
ORDER BY coalesce(cap.market_cap, 0) DESC, tail.adv DESC
