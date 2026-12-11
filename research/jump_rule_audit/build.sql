-- suspect_jump audit: build step (run by report.py). Read-only against lake.*; TEMP tables only.
-- Population: every prices_adjusted day with suspect_jump (abs(return_tr) > 45%) up to {AS_OF}.

-- 1. Flagged days.
CREATE OR REPLACE TEMP TABLE j AS
SELECT symbol, trade_date, close, volume, return_tr, is_penny, adj_confidence
FROM lake.prices_adjusted
WHERE suspect_jump AND trade_date <= DATE '{AS_OF}';

-- 2. Neighbouring bars (raw close, raw volume) from 40 calendar days before to 10 after, traded bars only.
CREATE OR REPLACE TEMP TABLE nb AS
SELECT j.symbol, j.trade_date AS jd, p.trade_date, p.close, p.volume
FROM j JOIN lake.prices_adjusted p
  ON p.symbol = j.symbol AND p.trade_date BETWEEN j.trade_date - 40 AND j.trade_date + 10
WHERE p.traded AND p.trade_date <> j.trade_date;

-- 3. Per flagged day: previous and next traded raw close, median volume of the 20 prior traded sessions.
CREATE OR REPLACE TEMP TABLE jf AS
WITH prev AS (
  SELECT symbol, jd, arg_max(close, trade_date) AS prev_close, max(trade_date) AS prev_date
  FROM nb WHERE trade_date < jd GROUP BY ALL),
nxt AS (
  SELECT symbol, jd, arg_min(close, trade_date) AS next_close, min(trade_date) AS next_date
  FROM nb WHERE trade_date > jd GROUP BY ALL),
vol AS (
  SELECT symbol, jd, median(volume) AS med_vol20, count(*) AS n_vol FROM (
    SELECT *, row_number() OVER (PARTITION BY symbol, jd ORDER BY trade_date DESC) AS r FROM nb WHERE trade_date < jd)
  WHERE r <= 20 GROUP BY ALL)
SELECT j.*, prev.prev_close, prev.prev_date, nxt.next_close, nxt.next_date, vol.med_vol20, vol.n_vol,
       ln(j.close / prev.prev_close) AS ln_raw,
       j.volume / nullif(vol.med_vol20, 0) AS vr,
       abs(hash(j.symbol)) % 2 = 0 AS is_train
FROM j
LEFT JOIN prev ON prev.symbol = j.symbol AND prev.jd = j.trade_date
LEFT JOIN nxt ON nxt.symbol = j.symbol AND nxt.jd = j.trade_date
LEFT JOIN vol ON vol.symbol = j.symbol AND vol.jd = j.trade_date;

-- 4. Cover-page share counts (raw, as reported) bracketing the day, each within 200 days.
CREATE OR REPLACE TEMP TABLE sh AS
SELECT symbol, as_of, median(shares_reported) AS shares
FROM lake.shares_outstanding
WHERE shares_source = 'dei' AND shares_reported > 0 AND as_of BETWEEN DATE '2015-01-01' AND DATE '2027-12-31'
  AND symbol IN (SELECT DISTINCT symbol FROM j)
GROUP BY ALL;

CREATE OR REPLACE TEMP TABLE jl AS
SELECT f.*, b.shares AS sh_before, b.as_of AS sh_before_asof, a.shares AS sh_after, a.as_of AS sh_after_asof,
       ln(a.shares / b.shares) AS ln_sh,
       (b.as_of >= f.trade_date - 200 AND a.as_of <= f.trade_date + 200) AS sh_ok
FROM jf f
ASOF LEFT JOIN sh b ON b.symbol = f.symbol AND b.as_of < f.trade_date
ASOF LEFT JOIN sh a ON a.symbol = f.symbol AND a.as_of >= f.trade_date;

-- 5. Truth labels (PLAN.md, in this order) and the candidate rules' keep decisions.
CREATE OR REPLACE TEMP TABLE labeled AS
WITH l AS (
  SELECT *, CASE
    WHEN prev_close IS NULL THEN 'GAP'
    WHEN abs(ln_raw) < 0.2 THEN 'ADJ'
    WHEN next_close IS NOT NULL AND abs(ln(next_close / prev_close)) < 0.15 THEN 'BAD'
    WHEN coalesce(sh_ok, false) AND abs(ln_sh) > 0.3 AND abs(ln_sh + ln_raw) < 0.25 THEN 'SPLIT'
    WHEN coalesce(sh_ok, false) AND abs(ln_sh) < 0.15 THEN 'REAL'
    ELSE 'UNKNOWN' END AS label
  FROM jl)
SELECT *, label IN ('ADJ', 'BAD', 'SPLIT') AS not_real,
  coalesce(vr >= 3, false) AS keep_r1,
  coalesce(vr >= 5, false) AS keep_r2,
  coalesce(vr >= 3 AND prev_close >= 5, false) AS keep_r3,
  coalesce(vr >= 3 AND abs(ln_raw) >= 0.2, false) AS keep_r4
FROM l;
