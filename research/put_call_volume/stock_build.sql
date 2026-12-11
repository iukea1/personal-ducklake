-- Angle B / C2 build: single-stock option-volume spikes, placebos and forward abnormal returns (read-only lake,
-- TEMP tables only). Run by stock.py, which pulls `ev`, `pl` and `wk` into local Parquet scratch files.
-- Windows (PLAN.md): TRAIN spike dates 2024-03-01..2025-06-30, HOLDOUT 2025-07-01..2026-11-04.

CREATE TEMP TABLE ses AS
SELECT trade_date AS d, row_number() OVER (ORDER BY trade_date)::INT AS si
FROM lake.sessions WHERE trade_date BETWEEN DATE '2024-02-01' AND DATE '2026-12-04';

CREATE TEMP TABLE ov AS
SELECT trade_date AS d, ticker,
       coalesce(sum(volume) FILTER (WHERE kind = 'C'), 0) AS cv,
       coalesce(sum(volume) FILTER (WHERE kind = 'P'), 0) AS pv
FROM lake.option_volume_daily WHERE class = 'equity' GROUP BY 1, 2;

CREATE TEMP TABLE rng AS SELECT ticker, min(d) AS lo, max(d) AS hi FROM ov GROUP BY 1;

-- prices: raw close (strike comparisons, $5 floor), clean and raw total-return logs
CREATE TEMP TABLE px AS
SELECT p.symbol, s.si, p.close,
       sum(ln(1 + coalesce(p.return_tr_clean, 0))) OVER w AS lc,
       sum(ln(1 + coalesce(p.return_tr, 0))) OVER w AS lr,
       p.return_tr_clean AS r
FROM lake.prices_adjusted p JOIN ses s ON s.d = p.trade_date
WHERE p.trade_date >= DATE '2024-02-01' AND (p.symbol IN (SELECT ticker FROM rng) OR p.symbol = 'SPY')
  AND p.return_tr_clean > -1 AND p.return_tr > -1
WINDOW w AS (PARTITION BY p.symbol ORDER BY s.si ROWS UNBOUNDED PRECEDING);

CREATE TEMP TABLE spy AS SELECT si, lc, lr, r FROM px WHERE symbol = 'SPY';

-- contract detail per ticker-session: premium dollars and short-dated (<= 10 sessions) OTM volume per kind.
-- CHUNKED: stock.py runs this once per calendar month of bar_date ({lo} .. {hi}) and appends (the reader's temp
-- space cap is ~7 GB: one pass over option_bars_clean overflowed it).
CREATE TEMP TABLE ob AS
SELECT b.ticker, s.si,
       sum(b.volume * b.vwap * 100) FILTER (WHERE b.kind = 'C') AS prem_c,
       sum(b.volume * b.vwap * 100) FILTER (WHERE b.kind = 'P') AS prem_p,
       sum(b.volume) FILTER (WHERE b.kind = 'C' AND b.dte_sessions <= 10 AND b.strike > sp.close) AS sotm_c,
       sum(b.volume) FILTER (WHERE b.kind = 'P' AND b.dte_sessions <= 10 AND b.strike < sp.close) AS sotm_p,
       bool_or(sp.close IS NOT NULL) AS has_spot
FROM lake.option_bars_clean b
JOIN ses s ON s.d = b.session_date
LEFT JOIN px sp ON sp.symbol = b.ticker AND sp.si = s.si - 1
WHERE b.bar_date BETWEEN DATE '{lo}' AND DATE '{hi}' AND b.session_date >= DATE '2024-02-01' AND NOT b.is_adjusted AND NOT b.is_index
  AND b.ticker IN (SELECT ticker FROM rng)
GROUP BY 1, 2;

-- dense panel (missing session = 0 contracts) with 20-session bases
CREATE TEMP TABLE pb AS
WITH panel AS (
  SELECT r.ticker, s.d, s.si, coalesce(o.cv, 0) AS cv, coalesce(o.pv, 0) AS pv,
         coalesce(b.prem_c, 0) AS prem_c, coalesce(b.prem_p, 0) AS prem_p,
         CASE WHEN b.has_spot THEN coalesce(b.sotm_c, 0) END AS sotm_c,
         CASE WHEN b.has_spot THEN coalesce(b.sotm_p, 0) END AS sotm_p
  FROM rng r JOIN ses s ON s.d BETWEEN r.lo AND r.hi
  LEFT JOIN ov o ON o.ticker = r.ticker AND o.d = s.d
  LEFT JOIN ob b ON b.ticker = r.ticker AND b.si = s.si)
SELECT *, cv + pv AS tv,
       avg(cv + pv) OVER w AS a20, avg(cv) OVER w AS c20, avg(pv) OVER w AS p20,
       avg(prem_c) OVER w AS pc20, avg(prem_p) OVER w AS pp20, count(*) OVER w AS n20
FROM panel WINDOW w AS (PARTITION BY ticker ORDER BY si ROWS BETWEEN 20 PRECEDING AND 1 PRECEDING);

-- candidates: full base, a price on t, prior close >= $5, inside a window
CREATE TEMP TABLE cand AS
WITH c AS (
  SELECT p.*, CASE WHEN p.d BETWEEN DATE '2024-03-01' AND DATE '2025-06-30' THEN 'TRAIN'
                   WHEN p.d BETWEEN DATE '2025-07-01' AND DATE '2026-11-04' THEN 'HOLDOUT' END AS win,
         x.r AS r_t, x.lc AS lc_t, x.lr AS lr_t, y.r AS spy_t, y.lc AS slc_t, y.lr AS slr_t,
         p.tv >= 10000 AND p.tv >= 3 * p.a20 AS spike,
         p.cv / greatest(p.c20, 1) AS cm, p.pv / greatest(p.p20, 1) AS pm
  FROM pb p
  JOIN px x ON x.symbol = p.ticker AND x.si = p.si
  JOIN px x1 ON x1.symbol = p.ticker AND x1.si = p.si - 1
  JOIN spy y ON y.si = p.si
  WHERE p.n20 = 20 AND x1.close >= 5 AND x.r IS NOT NULL)
SELECT *, r_t - spy_t AS abn_t,
       max(CASE WHEN spike THEN si END) OVER (PARTITION BY ticker ORDER BY si ROWS BETWEEN 4 PRECEDING AND 4 FOLLOWING)
         IS NOT NULL AS near_spike
FROM c WHERE win IS NOT NULL;

-- forward returns from close t to close t+h (as-of the last price on or before t+h; delisting return added)
CREATE TEMP TABLE fwd AS
WITH base AS (SELECT ticker, si, lc_t, lr_t, slc_t, slr_t FROM cand WHERE spike OR NOT near_spike),
hs AS (SELECT unnest([1, 5, 21]) AS h),
j AS (
  SELECT b.ticker, b.si, hs.h, b.lc_t, b.lr_t, b.slc_t, b.slr_t, b.si + hs.h AS ti FROM base b, hs)
SELECT j.ticker, j.si, j.h,
       exp(x.lc - j.lc_t) * CASE WHEN x.si < j.ti THEN 1 + coalesce(dl.terminal_return, 0) ELSE 1 END
         - exp(y.lc - j.slc_t) AS abn,
       exp(x.lr - j.lr_t) * CASE WHEN x.si < j.ti THEN 1 + coalesce(dl.terminal_return, 0) ELSE 1 END
         - exp(y.lr - j.slr_t) AS abn_raw,
       x.si < j.ti AS stopped
FROM j
ASOF JOIN px x ON x.symbol = j.ticker AND x.si <= j.ti
JOIN spy y ON y.si = j.ti
LEFT JOIN ses sx ON sx.si = x.si
LEFT JOIN lake.delisting_returns dl ON dl.symbol = j.ticker AND dl.last_trade_date = sx.d AND x.si < j.ti;

CREATE TEMP TABLE fw AS
SELECT ticker, si,
       any_value(abn) FILTER (WHERE h = 1) AS abn1, any_value(abn) FILTER (WHERE h = 5) AS abn5,
       any_value(abn) FILTER (WHERE h = 21) AS abn21,
       any_value(abn_raw) FILTER (WHERE h = 5) AS raw5, any_value(abn_raw) FILTER (WHERE h = 21) AS raw21
FROM fwd GROUP BY 1, 2;

-- events
CREATE TEMP TABLE ev AS
WITH e AS (
  SELECT c.*, CASE WHEN cm >= 3 AND cm >= 2 * pm THEN 'call' WHEN pm >= 3 AND pm >= 2 * cm THEN 'put' ELSE 'mixed' END AS side
  FROM cand c WHERE spike),
er AS (SELECT DISTINCT r.symbol AS ticker, s.si FROM lake.earnings_releases_sec r JOIN ses s ON s.d = r.reaction_session
       WHERE r.symbol IS NOT NULL),
q AS (SELECT win, quantile_cont(abn_t, [0.2, 0.4, 0.6, 0.8]) AS bp FROM e GROUP BY 1)
SELECT e.ticker, e.d, e.si, e.win, e.side, e.tv, e.a20, e.cv, e.pv, e.c20, e.p20, e.cm, e.pm, e.abn_t,
       e.prem_c, e.prem_p, e.pc20, e.pp20, e.sotm_c, e.sotm_p,
       CASE WHEN e.abn_t <= q.bp[1] THEN 1 WHEN e.abn_t <= q.bp[2] THEN 2 WHEN e.abn_t <= q.bp[3] THEN 3
            WHEN e.abn_t <= q.bp[4] THEN 4 ELSE 5 END AS mq,
       EXISTS (SELECT 1 FROM er WHERE er.ticker = e.ticker AND er.si BETWEEN e.si - 1 AND e.si + 1) AS earn,
       EXISTS (SELECT 1 FROM er WHERE er.ticker = e.ticker AND er.si BETWEEN e.si + 2 AND e.si + 10) AS pre_earn,
       EXISTS (SELECT 1 FROM lake.sp500_membership m WHERE m.prices_symbol = e.ticker AND m.start_date <= e.d
               AND (m.end_date IS NULL OR m.end_date > e.d)) AS sp500,
       f.abn1, f.abn5, f.abn21, f.raw5, f.raw21,
       row_number() OVER (PARTITION BY e.ticker, e.win ORDER BY e.si) AS k
FROM e JOIN q USING (win) LEFT JOIN fw f ON f.ticker = e.ticker AND f.si = e.si;

-- placebos: (1) random non-spike sessions of the same ticker/window; (2) same, within the event's move quintile.
-- 5 per event, ordered by a fixed hash (seed string 'pcv20261208').
CREATE TEMP TABLE pl AS
WITH q AS (SELECT win, quantile_cont(abn_t, [0.2, 0.4, 0.6, 0.8]) AS bp FROM cand WHERE spike GROUP BY 1),
c AS (
  SELECT c.ticker, c.si, c.win, c.abn_t,
         CASE WHEN c.abn_t <= q.bp[1] THEN 1 WHEN c.abn_t <= q.bp[2] THEN 2 WHEN c.abn_t <= q.bp[3] THEN 3
              WHEN c.abn_t <= q.bp[4] THEN 4 ELSE 5 END AS mq,
         hash(c.ticker || c.si::VARCHAR || 'pcv20261208') AS hh
  FROM cand c JOIN q USING (win) WHERE NOT c.spike AND NOT c.near_spike),
r1 AS (SELECT ticker, win, si, 'random' AS kind, 0 AS mq,
              (row_number() OVER (PARTITION BY ticker, win ORDER BY hh) + 4) // 5 AS k FROM c),
evq AS (SELECT ticker, win, mq, si AS esi, row_number() OVER (PARTITION BY ticker, win, mq ORDER BY si) AS kq FROM ev),
r2 AS (SELECT ticker, win, si, 'matched' AS kind, mq,
              (row_number() OVER (PARTITION BY ticker, win, mq ORDER BY hh) + 4) // 5 AS kq FROM c)
SELECT ev.ticker, ev.win, ev.si AS esi, 'random' AS kind, r1.si AS psi
FROM r1 JOIN ev ON ev.ticker = r1.ticker AND ev.win = r1.win AND ev.k = r1.k
UNION ALL
SELECT evq.ticker, evq.win, evq.esi, 'matched', r2.si
FROM r2 JOIN evq ON evq.ticker = r2.ticker AND evq.win = r2.win AND evq.mq = r2.mq AND evq.kq = r2.kq;

CREATE TEMP TABLE plr AS
SELECT pl.*, c.abn_t, f.abn1, f.abn5, f.abn21, f.raw5, f.raw21
FROM pl JOIN cand c ON c.ticker = pl.ticker AND c.si = pl.psi LEFT JOIN fw f ON f.ticker = pl.ticker AND f.si = pl.psi;

-- C2: weekly basket legs. Spikes of a calendar week enter at the close of the first session after the week's last
-- session and are held 5 sessions.
CREATE TEMP TABLE wk AS
WITH w AS (SELECT d, si, date_trunc('week', d) AS wk FROM ses),
we AS (SELECT wk, max(si) AS last_si FROM w GROUP BY 1),
e AS (SELECT ev.ticker, ev.side, ev.win, ev.sp500, w.wk, we.last_si + 1 AS ent, we.last_si + 6 AS ex,
             row_number() OVER (PARTITION BY ev.ticker, w.wk ORDER BY ev.si DESC) AS rn
      FROM ev JOIN w ON w.si = ev.si JOIN we ON we.wk = w.wk)
SELECT e.ticker, e.side, e.win, e.sp500, e.wk, e.ent,
       exp(x1.lc - x0.lc) * CASE WHEN x1.si < e.ex THEN 1 + coalesce(dl.terminal_return, 0) ELSE 1 END - 1 AS ret,
       exp(y1.lc - y0.lc) - 1 AS spy_ret
FROM e
JOIN px x0 ON x0.symbol = e.ticker AND x0.si = e.ent
ASOF JOIN px x1 ON x1.symbol = e.ticker AND x1.si <= e.ex
JOIN spy y0 ON y0.si = e.ent JOIN spy y1 ON y1.si = e.ex
LEFT JOIN ses sx ON sx.si = x1.si
LEFT JOIN lake.delisting_returns dl ON dl.symbol = e.ticker AND dl.last_trade_date = sx.d AND x1.si < e.ex
WHERE e.rn = 1;
