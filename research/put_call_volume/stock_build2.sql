-- Post-review (2026-12-08) light build: the candidate panel of stock_build.sql without the option-bar aggregate,
-- with prices kept on suspect-jump days so the raw `return_tr` control differs from the clean one. Run by
-- `stock.py build2`; exports cand2 (every candidate day with forward returns), pxd (daily returns) and jumps.

CREATE TEMP TABLE ses AS
SELECT trade_date AS d, row_number() OVER (ORDER BY trade_date)::INT AS si
FROM lake.sessions WHERE trade_date BETWEEN DATE '2024-02-01' AND DATE '2026-12-04';

CREATE TEMP TABLE ov AS
SELECT trade_date AS d, ticker,
       coalesce(sum(volume) FILTER (WHERE kind = 'C'), 0) AS cv,
       coalesce(sum(volume) FILTER (WHERE kind = 'P'), 0) AS pv
FROM lake.option_volume_daily WHERE class = 'equity' GROUP BY 1, 2;

CREATE TEMP TABLE rng AS SELECT ticker, min(d) AS lo, max(d) AS hi FROM ov GROUP BY 1;

-- every priced row (suspect-jump days included): clean log return counts a suspect day as 0, raw uses return_tr
CREATE TEMP TABLE px AS
SELECT p.symbol, s.si, p.close, p.return_tr_clean AS r, p.return_tr AS rr, coalesce(p.suspect_jump, false) AS jump,
       sum(ln(1 + coalesce(p.return_tr_clean, 0))) OVER w AS lc,
       sum(ln(1 + p.return_tr)) OVER w AS lr
FROM lake.prices_adjusted p JOIN ses s ON s.d = p.trade_date
WHERE p.trade_date >= DATE '2024-02-01' AND (p.symbol IN (SELECT ticker FROM rng) OR p.symbol = 'SPY')
  AND p.return_tr IS NOT NULL AND p.return_tr > -1
WINDOW w AS (PARTITION BY p.symbol ORDER BY s.si ROWS UNBOUNDED PRECEDING);

CREATE TEMP TABLE spy AS SELECT si, lc, lr, r FROM px WHERE symbol = 'SPY';

CREATE TEMP TABLE pb AS
WITH panel AS (
  SELECT r.ticker, s.d, s.si, coalesce(o.cv, 0) AS cv, coalesce(o.pv, 0) AS pv
  FROM rng r JOIN ses s ON s.d BETWEEN r.lo AND r.hi
  LEFT JOIN ov o ON o.ticker = r.ticker AND o.d = s.d)
SELECT *, cv + pv AS tv, avg(cv + pv) OVER w AS a20, avg(cv) OVER w AS c20, avg(pv) OVER w AS p20,
       count(*) OVER w AS n20
FROM panel WINDOW w AS (PARTITION BY ticker ORDER BY si ROWS BETWEEN 20 PRECEDING AND 1 PRECEDING);

-- spikes that land on suspect-jump days (excluded from the study, as before: no clean return on t)
CREATE TEMP TABLE jumps AS
SELECT count(*) FILTER (WHERE p.tv >= 10000) AS jump_days_10k,
       count(*) FILTER (WHERE p.tv >= 10000 AND x1.close >= 5) AS jump_days_10k_5usd,
       count(*) FILTER (WHERE p.tv >= 10000 AND p.tv >= 3 * p.a20 AND p.n20 = 20 AND x1.close >= 5) AS jump_spikes
FROM pb p JOIN px x ON x.symbol = p.ticker AND x.si = p.si AND x.jump
LEFT JOIN px x1 ON x1.symbol = p.ticker AND x1.si = p.si - 1
WHERE p.d BETWEEN DATE '2024-03-01' AND DATE '2026-11-04';

CREATE TEMP TABLE cand AS
WITH c AS (
  SELECT p.*, CASE WHEN p.d BETWEEN DATE '2024-03-01' AND DATE '2025-06-30' THEN 'TRAIN'
                   WHEN p.d BETWEEN DATE '2025-07-01' AND DATE '2026-11-04' THEN 'HOLDOUT' END AS win,
         x.r AS r_t, x.lc AS lc_t, x.lr AS lr_t, y.r AS spy_t, y.lc AS slc_t, y.lr AS slr_t,
         p.tv >= 10000 AND p.tv >= 3 * p.a20 AS spike
  FROM pb p
  JOIN px x ON x.symbol = p.ticker AND x.si = p.si
  JOIN px x1 ON x1.symbol = p.ticker AND x1.si = p.si - 1
  JOIN spy y ON y.si = p.si
  WHERE p.n20 = 20 AND x1.close >= 5 AND x.r IS NOT NULL)
SELECT *, r_t - spy_t AS abn_t,
       max(CASE WHEN spike THEN si END) OVER (PARTITION BY ticker ORDER BY si ROWS BETWEEN 4 PRECEDING AND 4 FOLLOWING)
         IS NOT NULL AS near_spike
FROM c WHERE win IS NOT NULL;

CREATE TEMP TABLE fwd AS
WITH hs AS (SELECT unnest([1, 5, 21]) AS h),
j AS (SELECT b.ticker, b.si, hs.h, b.lc_t, b.lr_t, b.slc_t, b.slr_t, b.si + hs.h AS ti
      FROM cand b, hs WHERE b.spike OR NOT b.near_spike)
SELECT j.ticker, j.si, j.h,
       exp(x.lc - j.lc_t) * CASE WHEN x.si < j.ti THEN 1 + coalesce(dl.terminal_return, 0) ELSE 1 END
         - exp(y.lc - j.slc_t) AS abn,
       exp(x.lr - j.lr_t) * CASE WHEN x.si < j.ti THEN 1 + coalesce(dl.terminal_return, 0) ELSE 1 END
         - exp(y.lr - j.slr_t) AS abn_raw
FROM j
ASOF JOIN px x ON x.symbol = j.ticker AND x.si <= j.ti
JOIN spy y ON y.si = j.ti
LEFT JOIN ses sx ON sx.si = x.si
LEFT JOIN lake.delisting_returns dl ON dl.symbol = j.ticker AND dl.last_trade_date = sx.d AND x.si < j.ti;

CREATE TEMP TABLE cand2 AS
SELECT c.ticker, c.d, c.si, c.win, c.spike, c.near_spike, c.cv, c.pv, c.tv, c.a20, c.c20, c.p20, c.abn_t,
       any_value(f.abn) FILTER (WHERE f.h = 1) AS abn1, any_value(f.abn) FILTER (WHERE f.h = 5) AS abn5,
       any_value(f.abn) FILTER (WHERE f.h = 21) AS abn21,
       any_value(f.abn_raw) FILTER (WHERE f.h = 1) AS raw1, any_value(f.abn_raw) FILTER (WHERE f.h = 5) AS raw5,
       any_value(f.abn_raw) FILTER (WHERE f.h = 21) AS raw21
FROM cand c LEFT JOIN fwd f ON f.ticker = c.ticker AND f.si = c.si
WHERE c.spike OR NOT c.near_spike
GROUP BY ALL;

CREATE TEMP TABLE pxd AS
SELECT x.symbol, x.si, x.r, x.rr, x.jump, y.r AS spy_r, y.r AS spy_rr
FROM px x JOIN spy y USING (si) WHERE x.symbol IN (SELECT DISTINCT ticker FROM cand WHERE spike);
