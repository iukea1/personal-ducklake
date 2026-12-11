-- One expiration's chain on one session, calls and puts side by side, with OI from the morning snapshots.
-- The contract range [ROOT0, ROOT:) makes DuckLake read only that root's files (SPX: also query SPXW0..SPXW:).
-- Closes are last trades (no quotes in the lake before options_eod); adjusted roots (MSFT1) are left out.
-- Params: $lo = root || '0', $hi = root || ':', $ticker, $day, $exp, $band (0.15 = strikes within 15% of spot).
WITH s AS (SELECT close AS spot FROM lake.silver.prices WHERE symbol = $ticker AND trade_date = $day AND adjustment = 'raw' AND feed = 'sip'),
o AS (
  SELECT o.contract, o.kind, o.strike, o.close, o.volume, o.trade_count
  FROM lake.option_bars_clean o, s
  WHERE o.contract >= $lo AND o.contract < $hi AND o.ticker = $ticker AND NOT o.is_adjusted
    AND o.session_date = $day AND o.bar_date BETWEEN $day::DATE - 7 AND $day AND o.expiration = $exp
    AND o.strike BETWEEN s.spot * (1 - $band) AND s.spot * (1 + $band)),
oi AS (SELECT contract, arg_max(open_interest, open_interest_date) AS oi FROM lake.open_interest_history
       WHERE contract IN (SELECT contract FROM o) AND open_interest_date <= $day GROUP BY 1)
SELECT o.strike, round(o.strike / any_value(s.spot) - 1, 3) AS moneyness,
       max(close) FILTER (WHERE kind = 'C') AS call_close, max(volume) FILTER (WHERE kind = 'C') AS call_vol,
       max(oi.oi) FILTER (WHERE kind = 'C') AS call_oi,
       max(close) FILTER (WHERE kind = 'P') AS put_close, max(volume) FILTER (WHERE kind = 'P') AS put_vol,
       max(oi.oi) FILTER (WHERE kind = 'P') AS put_oi
FROM o LEFT JOIN oi USING (contract), s GROUP BY o.strike ORDER BY o.strike
