-- Iteration-2 corrected build (data-audit fixes, 2026-12-08). Same spike rule as stock_build.sql, with:
--   B1 universe: every option ticker that is not an ETF/fund in security_master (the current `class` dropped
--      delisted / renamed firms), with prices; B2 returns: return_tr, suspect jumps kept unless uncorroborated
--      (no earnings reaction or non-dividend corporate event within a few days) AND (open unexplained_jump issue
--      or penny); version A keeps every jump, version B drops the uncorroborated ones; I4 split days flagged;
--   I3 ex-dividend next session flagged; I5 source-gap sessions -> NULL volume (not 0); base floor a20 >= 100.
-- Exports cand3 (candidates + spikes with forward returns, both versions) and pxd3 (daily returns).

CREATE TEMP TABLE ses AS
SELECT trade_date AS d, row_number() OVER (ORDER BY trade_date)::INT AS si
FROM lake.sessions WHERE trade_date BETWEEN DATE '2024-02-01' AND DATE '2026-12-04';

-- iteration 3: an option ticker renamed later (SQ -> XYZ) has its prices under the new symbol: psym maps it (two hops)
CREATE TEMP TABLE univ AS
SELECT DISTINCT o.ticker, coalesce(s2.renamed_to, s.renamed_to, o.ticker) AS psym
FROM lake.option_volume_daily o
LEFT JOIN lake.security_master s ON s.symbol = o.ticker
LEFT JOIN lake.security_master s2 ON s2.symbol = s.renamed_to
WHERE o.class IN ('equity', 'other') AND coalesce(s.quote_type, '') NOT IN ('ETF', 'MUTUALFUND');

CREATE TEMP TABLE ov AS
SELECT trade_date AS d, ticker,
       coalesce(sum(volume) FILTER (WHERE kind = 'C'), 0) AS cv, coalesce(sum(volume) FILTER (WHERE kind = 'P'), 0) AS pv
FROM lake.option_volume_daily WHERE ticker IN (SELECT ticker FROM univ) GROUP BY 1, 2;

-- source gaps: a full session whose total volume is < 60% of the median of the 10 sessions either side is NULL for
-- everyone; one whose ticker count is < 95% of that median (or 2024-03-18, 47 tickers missing per the data audit)
-- is NULL for the tickers missing that day. Early-close sessions are genuine low-volume days and are not gaps.
CREATE TEMP TABLE dayq AS
WITH t AS (SELECT s.d, s.si, coalesce(sum(o.cv + o.pv), 0) AS vol, count(o.ticker) AS nt
           FROM ses s LEFT JOIN ov o USING (d) GROUP BY 1, 2),
r AS (SELECT t.*, vol / nullif(median(vol) OVER w, 0) AS vol_ratio0, nt / nullif(median(nt) OVER w, 0) AS nt_ratio0
      FROM t WINDOW w AS (ORDER BY si ROWS BETWEEN 10 PRECEDING AND 10 FOLLOWING))
SELECT r.d, r.si, r.vol, r.nt,
       CASE WHEN coalesce(x.early_close, false) THEN 1 ELSE r.vol_ratio0 END AS vol_ratio,
       CASE WHEN r.d = DATE '2024-03-18' THEN 0 WHEN coalesce(x.early_close, false) THEN 1 ELSE r.nt_ratio0 END AS nt_ratio
FROM r LEFT JOIN lake.sessions x ON x.trade_date = r.d;

CREATE TEMP TABLE rng AS SELECT o.ticker, u.psym, min(o.d) AS lo, max(o.d) AS hi FROM ov o JOIN univ u USING (ticker) GROUP BY 1, 2;

CREATE TEMP TABLE er AS
SELECT DISTINCT r.symbol, s.si FROM lake.earnings_releases_sec r JOIN ses s ON s.d = r.reaction_session
WHERE r.symbol IS NOT NULL;
CREATE TEMP TABLE ce AS
SELECT DISTINCT c.symbol, c.ex_date FROM lake.corporate_events c
WHERE c.ex_date >= DATE '2024-01-01' AND c.event_type NOT IN ('cash_dividend', 'capital_gain', 'return_of_capital');
CREATE TEMP TABLE iss AS
SELECT DISTINCT symbol, event_date FROM lake.data_issues WHERE issue_type = 'unexplained_jump' AND status = 'open';

CREATE TEMP TABLE px0 AS
SELECT p.symbol, s.si, s.d, p.close, p.return_tr AS ra, coalesce(p.suspect_jump, false) AS jump,
       coalesce(p.is_penny, false) AS penny,
       p.split_factor IS DISTINCT FROM lag(p.split_factor) OVER (PARTITION BY p.symbol ORDER BY s.si)
         AND lag(p.split_factor) OVER (PARTITION BY p.symbol ORDER BY s.si) IS NOT NULL AS split_day
FROM lake.prices_adjusted p JOIN ses s ON s.d = p.trade_date
WHERE p.trade_date >= DATE '2024-02-01' AND (p.symbol IN (SELECT psym FROM rng) OR p.symbol = 'SPY')
  AND p.return_tr IS NOT NULL AND p.return_tr > -1;

CREATE TEMP TABLE px AS
WITH j AS (
  SELECT x.*,
         x.jump AND (EXISTS (SELECT 1 FROM er WHERE er.symbol = x.symbol AND er.si BETWEEN x.si - 1 AND x.si + 1)
                     OR EXISTS (SELECT 1 FROM ce WHERE ce.symbol = x.symbol AND ce.ex_date BETWEEN x.d - 2 AND x.d + 2))
           AS corroborated,
         EXISTS (SELECT 1 FROM iss WHERE iss.symbol = x.symbol AND iss.event_date = x.d) AS open_issue
  FROM px0 x)
SELECT *, jump AND NOT corroborated AND (open_issue OR penny) AS drop_jump,
       sum(ln(1 + ra)) OVER w AS la,
       sum(CASE WHEN jump AND NOT corroborated AND (open_issue OR penny) THEN 0 ELSE ln(1 + ra) END) OVER w AS lb,
       sum((jump AND NOT corroborated AND (open_issue OR penny))::INT) OVER w AS cdrop,
       sum(split_day::INT) OVER w AS csplit
FROM j WINDOW w AS (PARTITION BY symbol ORDER BY si ROWS UNBOUNDED PRECEDING);

CREATE TEMP TABLE spy AS SELECT si, ra, la FROM px WHERE symbol = 'SPY';

CREATE TEMP TABLE pb AS
WITH panel AS (
  SELECT r.ticker, r.psym, s.d, s.si,
         CASE WHEN q.vol_ratio < 0.6 THEN NULL WHEN o.ticker IS NULL AND q.nt_ratio < 0.95 THEN NULL
              ELSE coalesce(o.cv, 0) END AS cv,
         CASE WHEN q.vol_ratio < 0.6 THEN NULL WHEN o.ticker IS NULL AND q.nt_ratio < 0.95 THEN NULL
              ELSE coalesce(o.pv, 0) END AS pv
  FROM rng r JOIN ses s ON s.d BETWEEN r.lo AND r.hi
  JOIN dayq q ON q.si = s.si
  LEFT JOIN ov o ON o.ticker = r.ticker AND o.d = s.d)
SELECT *, cv + pv AS tv, avg(cv + pv) OVER w AS a20, avg(cv) OVER w AS c20, avg(pv) OVER w AS p20,
       count(cv) OVER w AS n20
FROM panel WINDOW w AS (PARTITION BY ticker ORDER BY si ROWS BETWEEN 20 PRECEDING AND 1 PRECEDING);

CREATE TEMP TABLE divx AS
SELECT DISTINCT d.symbol, s.si - 1 AS si FROM lake.dividends_clean d JOIN ses s ON s.d = d.ex_date
WHERE d.ex_date >= DATE '2024-02-01';

CREATE TEMP TABLE cand AS
WITH c AS (
  SELECT p.*, CASE WHEN p.d BETWEEN DATE '2024-03-01' AND DATE '2025-06-30' THEN 'TRAIN'
                   WHEN p.d BETWEEN DATE '2025-07-01' AND DATE '2026-11-04' THEN 'HOLDOUT' END AS win,
         x.ra AS r_t, x.jump AS jump_t, x.drop_jump AS drop_t, x.la AS la_t, x.lb AS lb_t, x.cdrop AS cdrop_t,
         y.ra AS spy_t, y.la AS sla_t,
         x.csplit - coalesce(x20.csplit, 0) > 0 AS split_recent,
         p.tv >= 10000 AND p.tv >= 3 * p.a20 AND p.a20 >= 100 AS spike,
         EXISTS (SELECT 1 FROM divx WHERE divx.symbol = p.psym AND divx.si = p.si) AS exdiv_next
  FROM pb p
  JOIN px x ON x.symbol = p.psym AND x.si = p.si
  JOIN px x1 ON x1.symbol = p.psym AND x1.si = p.si - 1
  LEFT JOIN px x20 ON x20.symbol = p.psym AND x20.si = p.si - 21
  JOIN spy y ON y.si = p.si
  WHERE p.n20 >= 18 AND x1.close >= 5 AND p.tv IS NOT NULL)
SELECT *, r_t - spy_t AS abn_t,
       max(CASE WHEN spike THEN si END) OVER (PARTITION BY ticker ORDER BY si ROWS BETWEEN 4 PRECEDING AND 4 FOLLOWING)
         IS NOT NULL AS near_spike
FROM c WHERE win IS NOT NULL;

CREATE TEMP TABLE fwd AS
WITH hs AS (SELECT unnest([1, 5, 21]) AS h),
j AS (SELECT b.ticker, b.psym, b.si, hs.h, b.la_t, b.lb_t, b.cdrop_t, b.sla_t, b.si + hs.h AS ti
      FROM cand b, hs WHERE b.spike OR NOT b.near_spike)
SELECT j.ticker, j.si, j.h,
       exp(x.la - j.la_t) * CASE WHEN x.si < j.ti THEN 1 + coalesce(dl.terminal_return, 0) ELSE 1 END - exp(y.la - j.sla_t) AS fa,
       CASE WHEN x.cdrop = j.cdrop_t THEN
         exp(x.lb - j.lb_t) * CASE WHEN x.si < j.ti THEN 1 + coalesce(dl.terminal_return, 0) ELSE 1 END - exp(y.la - j.sla_t) END AS fb,
       x.si < j.ti AND dl.terminal_return IS NOT NULL AS delist_used
FROM j
ASOF JOIN px x ON x.symbol = j.psym AND x.si <= j.ti
JOIN spy y ON y.si = j.ti
LEFT JOIN ses sx ON sx.si = x.si
LEFT JOIN lake.delisting_returns dl ON dl.symbol = j.psym AND dl.last_trade_date = sx.d AND x.si < j.ti;

CREATE TEMP TABLE cand3 AS
SELECT c.ticker, c.psym, c.d, c.si, c.win, c.spike, c.near_spike, c.cv, c.pv, c.tv, c.a20, c.c20, c.p20, c.abn_t,
       c.jump_t, c.drop_t, c.split_recent, c.exdiv_next,
       any_value(f.fa) FILTER (WHERE f.h = 1) AS a1, any_value(f.fa) FILTER (WHERE f.h = 5) AS a5,
       any_value(f.fa) FILTER (WHERE f.h = 21) AS a21,
       any_value(f.fb) FILTER (WHERE f.h = 1) AS b1, any_value(f.fb) FILTER (WHERE f.h = 5) AS b5,
       any_value(f.fb) FILTER (WHERE f.h = 21) AS b21,
       bool_or(f.delist_used) AS delist_used
FROM cand c LEFT JOIN fwd f ON f.ticker = c.ticker AND f.si = c.si
WHERE c.spike OR NOT c.near_spike
GROUP BY ALL;

CREATE TEMP TABLE pxd3 AS
SELECT x.symbol, x.si, x.ra, CASE WHEN x.drop_jump THEN NULL ELSE x.ra END AS rb, y.ra AS spy_r
FROM px x JOIN spy y USING (si) WHERE x.symbol IN (SELECT DISTINCT psym FROM cand WHERE spike);

CREATE TEMP TABLE gaps AS
SELECT d, vol_ratio, nt_ratio FROM dayq WHERE vol_ratio < 0.6 OR nt_ratio < 0.95 ORDER BY d;

CREATE TEMP TABLE univ_stats AS
SELECT (SELECT count(*) FROM univ) AS tickers_univ, (SELECT count(*) FROM univ WHERE psym <> ticker) AS tickers_renamed_mapped,
       (SELECT count(*) FROM univ u LEFT JOIN lake.security_master s ON s.symbol = u.ticker WHERE s.quote_type IS NULL) AS tickers_no_quote_type,
       (SELECT count(DISTINCT ticker) FROM lake.option_volume_daily WHERE class = 'equity') AS tickers_equity_class,
       (SELECT count(*) FROM px WHERE jump) AS jump_rows, (SELECT count(*) FROM px WHERE jump AND corroborated) AS jump_corroborated,
       (SELECT count(*) FROM px WHERE drop_jump) AS jump_dropped;
