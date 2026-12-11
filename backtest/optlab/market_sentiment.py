"""Market tab `sentiment` (GET /api/market/sentiment): insider buying (SEC Forms 3/4/5), analyst rating changes and
the news pulse. Every number is computed in DuckDB; Python only reshapes.

Rows come from the ETL's gold tables (lake.insider_activity, lake.analyst_actions, lake.news_mentions_daily), which
scripts/derive.py keeps up to date on arrival time, so late Form 4s and SEC's quarterly files are included. Each
source has one function below (insider_rows(), analyst_rows(), news_counts()) that returns a SQL table expression
with the columns this module's SQL expects; each build aggregates them in DuckDB (weekly series, clusters, top
lists). The gold tables' own flags (insider is_duplicate / is_future_dated / ticker, analyst action) are not used:
the rules below are the panel's own, so the numbers match the earlier local stores row for row.

Insider buying (lake.insider_activity, from lake.silver.insider_transactions):
  Lines: non-derivative lines with code P (acquired) = buy or S (disposed) = sell, shares > 0, price > 0, value under
  $500M (bigger lines are data-entry errors such as $2e16). The table has no security title, so "common stock"
  means non-derivative.
  Amendments and duplicate filings are folded at aggregation: identical (issuer, insider, date, class, shares,
  price) lines count once per accession, keeping the largest per-accession count. Future transaction dates are
  ignored. The lake loads SEC's quarterly Form 345 files, so the data is complete only to the end of the last
  published quarter: `data_end` is the newest weekday with at least 60% of the median weekday line count over the
  150 days before the newest line, and every window ends there, not today. transaction_date is the trade date; the
  market learns of it up to two business days later (the Form 4 deadline). Weekly: distinct buying vs selling
  (issuer, insider) pairs and dollars per ISO week from 2006 (dense from 2006). Clusters: >= 3 distinct insiders
  buying one company within 14 days, inside the 60 days ending data_end, counting only insider-days of $10k+.
  CIK -> ticker: lake.issuer_links candidates, ETFs/funds left out (BMO's CIK also lists its ETNs), preferring an
  EQUITY profile, no '.' (BAC.PRB), the SEC-listed method, then the shortest symbol.

Insider roles and 10b5-1 (lake.insider_activity_roles = insider_activity + each owner's Form 4 boxes and the
  filing's Rule 10b5-1 box; added 2026-12-06): the same lines and filters as above (_roles_src()).
  Weekly: buyers by role (role = the most senior box: officer > director > ten_percent_owner; ~2% of lines have
  none and count only in the all-buyers line) with 4-week sums, and sellers split by the 10b5-1 box from PLAN_START
  (2023-04-01, when SEC added it; NULL before): sellers_plan ticked, sellers_noplan not ticked or blank.
  Clusters: per issuer, the roles of everyone buying in the lookback window, ceo_cfo (an officer_title naming the
  CEO or CFO), plan_buyers (filing ticked 10b5-1) and the officer titles as filed. The buyer/seller ratio is
  unchanged (all buyers, all sellers).

Options put/call (payload cboe_pc, optlab/market_cboe.py): Cboe EQUITY and TOTAL put/call volume ratios 2003 on,
  10-day mean of daily ratios, percentiles since 2003 and over 5 years. Context only: not an input to anything.

Analyst activity (lake.analyst_actions, from lake.silver.analyst_rating_changes; sector from lake.silver.profiles):
  One row per (symbol, graded_at, firm) with action up / down / init / main / reit and the price-target change.
  History is collected per symbol from Yahoo snapshots, so it is denser for later years (~11k rows in 2012, ~60k a
  year since 2024); the weekly chart starts in 2012 and earlier weeks undercount.

News pulse (lake.silver.news, lake.news_mentions_daily, lake.news_symbols):
  Articles per US/Eastern day straight from lake.silver.news (with or without tickers). Mentions per (session,
  current ticker) from lake.news_mentions_daily: articles minus broadcast_articles, the ones tagging more than 10
  tickers (the gold table's BROADCAST_SYMBOLS, equal to NEWS_MAX_SYMBOLS), which are left out of the ranking.
  Mentions over the last 5 sessions vs the 12 five-session blocks before them, on each ticker's share of a block;
  z = (this week - average) / max(std, 1 mention). Headlines for the top names come from lake.news_symbols and
  lake.silver.news over the week only.

PANELS (badges, optlab/market_panels.py): put/call = cboe, no study. Insider tiles (4-week buyers/sellers, ratio,
cluster count) = insider_clusters; the weekly buyers/sellers chart splits by role and the 10b5-1 box =
insider_roles; cluster buys = insider_clusters (+ prices for the move since). Analysts and news: no study (news
tickers + prices for the week's move). The insider date runs months behind by design (SEC's quarterly files).
"""
from __future__ import annotations

import time

import pandas as pd

from optlab import data, market, market_cboe

PANELS = {
    'sentiment_putcall': {'sources': ['cboe'], 'study': None},
    'sentiment_insider_tiles': {'sources': ['insider'], 'study': 'insider_clusters'},
    'sentiment_insider_weekly': {'sources': ['insider'], 'study': 'insider_roles'},
    'sentiment_clusters': {'sources': ['insider', 'prices'], 'study': 'insider_clusters'},
    'sentiment_analysts': {'sources': ['analysts'], 'study': None},
    'sentiment_news_daily': {'sources': ['news'], 'study': None},
    'sentiment_news_tickers': {'sources': ['news', 'prices'], 'study': None},
}

INSIDER_START = '2006-01-01'
LINE_MAX_USD = 5e8            # per-line cap: larger lines are data-entry errors in the source
CLUSTER_MIN_INSIDERS = 3
CLUSTER_WINDOW_DAYS = 14
CLUSTER_LOOKBACK_DAYS = 60
CLUSTER_MIN_USD = 10_000      # an insider's buys on one day below this are left out of clusters
NEWS_MAX_SYMBOLS = 10
NEWS_MIN_MENTIONS = 10        # this week's mentions needed to rank on the z-score
ANALYST_DAYS = 30


def _lit(p) -> str:
    return "'" + str(p).replace("'", "''") + "'"


# ------------------------------------------------------------------------------------------- insiders

# issuer CIK -> one ticker (see the module docstring)
_TICKER_CTE = """
tk AS (
  SELECT l.issuer_cik, l.symbol FROM lake.issuer_links l LEFT JOIN lake.silver.profiles p USING (symbol)
  WHERE coalesce(p.quote_type, '') NOT IN ('ETF', 'MUTUALFUND')
  QUALIFY row_number() OVER (PARTITION BY l.issuer_cik ORDER BY (p.quote_type IS DISTINCT FROM 'EQUITY'),
            contains(l.symbol, '.'), CASE l.method WHEN 'sec_current' THEN 0 WHEN 'sec_tickers' THEN 1 ELSE 2 END,
            length(l.symbol), l.symbol) = 1)"""


def _insider_daily(src: str, lo: str | None = None) -> str:
    """CTEs over the stored rows: deduplicated lines (u) and one row per (day, issuer, insider, class) (daily)."""
    rng = f"AND d >= {lo}" if lo else ''
    return f"""
t AS (
  SELECT issuer_cik, owner, d, cls, shares, px, accession_number, count(*) AS c
  FROM {src} WHERE d <= current_date {rng}
  GROUP BY issuer_cik, owner, d, cls, shares, px, accession_number),
u AS (
  SELECT issuer_cik, owner, d, cls, shares, px, max(c) AS c
  FROM t GROUP BY issuer_cik, owner, d, cls, shares, px),
daily AS (
  SELECT d, issuer_cik, owner, cls, sum(c * shares * px) AS usd
  FROM u GROUP BY d, issuer_cik, owner, cls)"""


def _data_end_sql(src: str) -> str:
    return f"""
WITH n AS (SELECT d, count(*) AS n FROM {src} WHERE d <= current_date AND isodow(d) <= 5 GROUP BY 1),
w AS (SELECT * FROM n WHERE d > (SELECT max(d) FROM n) - 150)
SELECT max(d) FILTER (WHERE n >= 0.6 * (SELECT median(n) FROM w)) AS data_end FROM w"""


def _series_sql(src: str, de: str) -> str:
    """Weekly buyers/sellers and dollars through the last complete week before data_end, the 4-week buyer/seller
    ratio and its percentile among all weeks since 2006."""
    return f"""
WITH {_insider_daily(src)},
w AS (
  SELECT date_trunc('week', d)::DATE AS week,
         count(DISTINCT (issuer_cik, owner)) FILTER (WHERE cls = 'buy') AS buyers,
         count(DISTINCT (issuer_cik, owner)) FILTER (WHERE cls = 'sell') AS sellers,
         sum(usd) FILTER (WHERE cls = 'buy') AS buy_usd, sum(usd) FILTER (WHERE cls = 'sell') AS sell_usd
  FROM daily WHERE d <= {de} GROUP BY 1 HAVING date_trunc('week', d)::DATE + 6 <= {de}),
r AS (SELECT *, sum(buyers) OVER x AS buyers4, sum(sellers) OVER x AS sellers4, sum(buy_usd) OVER x AS buy_usd4,
             sum(sell_usd) OVER x AS sell_usd4, sum(buyers) OVER x / nullif(sum(sellers) OVER x, 0) AS ratio4
      FROM w WINDOW x AS (ORDER BY week ROWS 3 PRECEDING))
SELECT week AS date, buyers, sellers, round(buy_usd) AS buy_usd, round(sell_usd) AS sell_usd, buyers4, sellers4,
       round(buy_usd4) AS buy_usd4, round(sell_usd4) AS sell_usd4, round(ratio4, 4) AS ratio4,
       round(percent_rank() OVER (ORDER BY ratio4), 4) AS ratio4_pct
FROM r ORDER BY week"""


def _cluster_sql(src: str, de: str) -> str:
    return f"""
WITH {_insider_daily(src, f"{de} - INTERVAL {CLUSTER_LOOKBACK_DAYS + CLUSTER_WINDOW_DAYS + 1} DAY")},{_TICKER_CTE},
day AS (SELECT * FROM daily WHERE cls = 'buy' AND usd >= {CLUSTER_MIN_USD} AND d <= {de}),
win AS (
  SELECT *, count(DISTINCT owner) OVER (PARTITION BY issuer_cik ORDER BY d
            RANGE BETWEEN INTERVAL {CLUSTER_WINDOW_DAYS - 1} DAY PRECEDING AND CURRENT ROW) AS k
  FROM day)
SELECT issuer_cik, any_value(tk.symbol) AS symbol, count(DISTINCT owner) AS insiders, round(sum(usd)) AS usd,
       min(d) AS first_buy, max(d) AS last_buy, max(k) AS max_in_14d, count(DISTINCT d) AS buy_days
FROM win LEFT JOIN tk USING (issuer_cik) WHERE d > {de} - INTERVAL {CLUSTER_LOOKBACK_DAYS} DAY
GROUP BY 1 HAVING max(k) >= {CLUSTER_MIN_INSIDERS}"""


def _px_sql(symbols, since: str) -> str:
    """Adjusted closes for a literal symbol list (a subquery IN-list doesn't reach the prices_adjusted scan; a
    literal one skips files by symbol)."""
    lst = ','.join(_lit(s) for s in sorted(set(s for s in symbols if isinstance(s, str)))) or "''"
    return f"""SELECT symbol, trade_date, close_adj FROM lake.prices_adjusted
               WHERE symbol IN ({lst}) AND trade_date >= DATE '{since}' AND close_adj > 0"""


def _names_sql(ciks) -> str:
    lst = ','.join(_lit(c) for c in sorted(set(ciks))) or "''"
    return f"""SELECT issuer_cik, any_value(company_name) AS name FROM lake.silver.issuer_ticker_map
               WHERE issuer_cik IN ({lst}) GROUP BY 1"""


# per cluster: name, sector, the move from the close on/before the first buy to the latest close; new_listing = the
# symbol's first bar in the price window is more than a week after the window start (insiders buying in an IPO)
CLUSTER_PICK_SQL = """
WITH last AS (SELECT symbol, arg_max(close_adj, trade_date) AS px_last, max(trade_date) AS px_date,
                     min(trade_date) AS px_first FROM px GROUP BY 1)
SELECT cl.issuer_cik, cl.symbol, nm.name, pr.sector, cl.insiders, cl.max_in_14d, cl.buy_days, cl.usd, cl.first_buy,
       cl.last_buy, round(last.px_last / f.close_adj - 1, 4) AS move, last.px_date,
       last.px_first > (SELECT min(trade_date) FROM px) + INTERVAL 7 DAY AS new_listing
FROM cl LEFT JOIN last USING (symbol) LEFT JOIN nm USING (issuer_cik) LEFT JOIN pr USING (symbol)
ASOF LEFT JOIN px f ON f.symbol = cl.symbol AND f.trade_date <= cl.first_buy
ORDER BY cl.usd DESC"""


def insider_rows() -> str:
    """The buy/sell lines as a SQL table expression over the gold table lake.insider_activity (non-derivative lines
    only), classified with this module's rules: issuer_cik, accession_number, owner, d, cls ('buy'/'sell'), shares,
    px. The ticker is picked per issuer for the clusters only (_TICKER_CTE)."""
    return f"""(
  SELECT issuer_cik, accession_number, reporting_owner_cik AS owner, transaction_date AS d,
         CASE WHEN transaction_code = 'P' THEN 'buy' ELSE 'sell' END AS cls, shares, price_per_share AS px
  FROM lake.insider_activity
  WHERE ((transaction_code = 'P' AND acquired_disposed = 'A') OR (transaction_code = 'S' AND acquired_disposed = 'D'))
    AND shares > 0 AND price_per_share > 0 AND shares * price_per_share < {LINE_MAX_USD}
    AND transaction_date >= DATE '{INSIDER_START}')"""


PLAN_START = '2023-04-01'    # SEC added the Rule 10b5-1 box to Forms 4/5 on 2023-04-01


def _roles_src() -> str:
    """The same buy/sell lines as insider_rows(), from lake.insider_activity_roles (insider_activity + the owner's
    role and the filing's 10b5-1 box): adds role ('officer' > 'director' > 'ten_percent_owner' > 'other', NULL when no
    box), title (officer_title) and plan (aff_10b5_one; NULL before 2023-04 or blank)."""
    return insider_rows().replace('FROM lake.insider_activity\n', 'FROM lake.insider_activity_roles\n').replace(
        'shares, price_per_share AS px', 'shares, price_per_share AS px, role, officer_title AS title, aff_10b5_one AS plan')


def _roles_weekly_sql(de: str) -> str:
    """Per ISO week (same weeks as _series_sql): distinct buying (company, insider) pairs by role, and selling pairs
    split by the 10b5-1 box (weeks from PLAN_START only; NULL before), with 4-week sums."""
    roles = ('officer', 'director', 'ten_percent_owner')
    by = ',\n         '.join(f"count(DISTINCT (issuer_cik, owner)) FILTER (WHERE cls = 'buy' AND role = '{r}') AS buyers_{r}"
                             for r in roles)
    four = ', '.join(f'sum(buyers_{r}) OVER x AS buyers_{r}4' for r in roles)
    return f"""
WITH b AS (SELECT * FROM {_roles_src()} WHERE d <= {de}),
w AS (
  SELECT date_trunc('week', d)::DATE AS week,
         {by},
         count(DISTINCT (issuer_cik, owner)) FILTER (WHERE cls = 'sell' AND plan) AS sellers_plan,
         count(DISTINCT (issuer_cik, owner)) FILTER (WHERE cls = 'sell' AND NOT coalesce(plan, false)) AS sellers_noplan
  FROM b GROUP BY 1 HAVING date_trunc('week', d)::DATE + 6 <= {de})
SELECT week AS date, * EXCLUDE (week, sellers_plan, sellers_noplan), {four},
       CASE WHEN week >= DATE '{PLAN_START}' THEN sellers_plan END AS sellers_plan,
       CASE WHEN week >= DATE '{PLAN_START}' THEN sellers_noplan END AS sellers_noplan,
       CASE WHEN week >= DATE '{PLAN_START}' + 21 THEN sum(sellers_noplan) OVER x END AS sellers_noplan4
FROM w WINDOW x AS (ORDER BY week ROWS 3 PRECEDING) ORDER BY week"""


def _cluster_roles_sql(ciks, de: str) -> str:
    """Per cluster issuer: the roles of every insider buying (code P lines, same filters) in the cluster lookback
    window, whether a CEO/CFO is among them, and how many buyers' filings ticked the 10b5-1 box."""
    lst = ','.join(_lit(c) for c in sorted(set(ciks))) or "''"
    return f"""
WITH b AS (SELECT * FROM {_roles_src()}
           WHERE cls = 'buy' AND issuer_cik IN ({lst}) AND d <= {de} AND d > {de} - INTERVAL {CLUSTER_LOOKBACK_DAYS} DAY)
SELECT issuer_cik,
       count(DISTINCT owner) FILTER (WHERE role = 'officer') AS officers,
       count(DISTINCT owner) FILTER (WHERE role = 'director') AS directors,
       count(DISTINCT owner) FILTER (WHERE role = 'ten_percent_owner') AS ten_pct,
       count(DISTINCT owner) FILTER (WHERE role IS NULL OR role = 'other') AS other_role,
       bool_or(regexp_matches(coalesce(title, ''), '(?i)chief exec|\\bCEO\\b|chief financial|\\bCFO\\b')) AS ceo_cfo,
       count(DISTINCT owner) FILTER (WHERE plan) AS plan_buyers,
       list(DISTINCT title ORDER BY title) FILTER (WHERE title IS NOT NULL) AS titles
FROM b GROUP BY 1"""


def _insider(q) -> dict:
    src = insider_rows()
    de_ts = q(_data_end_sql(src))['data_end'].iloc[0]
    de = f"DATE '{de_ts:%Y-%m-%d}'"
    series = q(_series_sql(src, de))
    cl = q(_cluster_sql(src, de))
    px = q(_px_sql(cl['symbol'], f'{de_ts - pd.Timedelta(days=120):%Y-%m-%d}'))
    nm = q(_names_sql(cl['issuer_cik']))
    pr = q(f"SELECT symbol, sector FROM lake.silver.profiles WHERE symbol IN ({','.join(_lit(s) for s in cl['symbol'].dropna()) or chr(39) * 2})")
    clusters = q(CLUSTER_PICK_SQL, cl=cl, px=px, nm=nm, pr=pr)
    ro = q(_cluster_roles_sql(cl['issuer_cik'], de))
    clusters = q("SELECT c.*, r.* EXCLUDE (issuer_cik) FROM clusters c LEFT JOIN ro r USING (issuer_cik) ORDER BY c.usd DESC",
                 clusters=clusters, ro=ro)
    roles = q(_roles_weekly_sql(de))
    series = q("SELECT s.*, r.* EXCLUDE (date) FROM series s LEFT JOIN roles r USING (date) ORDER BY s.date",
               series=series, roles=roles)
    return {'data_end': f'{de_ts:%Y-%m-%d}', 'series': series, 'clusters': clusters}


# ------------------------------------------------------------------------------------------- analysts

def _analyst_sqls(src: str) -> dict[str, str]:
    base = f"""r AS (SELECT * FROM {src} WHERE d >= DATE '2012-01-01'),
ao AS (SELECT max(d) AS mx FROM r),
m AS (SELECT r.*, coalesce(nullif(p.sector, ''), 'Unknown') AS sector FROM r CROSS JOIN ao
      LEFT JOIN lake.silver.profiles p ON p.symbol = r.symbol WHERE r.d > ao.mx - {ANALYST_DAYS})"""
    return {
        'an_sector': f"""WITH {base}
SELECT sector, count(*) FILTER (WHERE cls = 'up') AS up, count(*) FILTER (WHERE cls = 'down') AS down,
       count(*) FILTER (WHERE cls = 'up') - count(*) FILTER (WHERE cls = 'down') AS net,
       count(*) FILTER (WHERE cls = 'init') AS init, count(*) AS n, count(DISTINCT symbol) AS names,
       round(median(pt_chg), 4) AS pt_med, count(pt_chg) AS pt_n
FROM m GROUP BY 1 ORDER BY net DESC, sector""",
        'an_weekly': f"""WITH {base}
SELECT date_trunc('week', d)::DATE AS date, count(*) FILTER (WHERE cls = 'up') AS up,
       count(*) FILTER (WHERE cls = 'down') AS down, count(*) AS n
FROM r, ao WHERE date_trunc('week', d)::DATE + 4 <= ao.mx   -- weeks whose Mon-Fri are all in
GROUP BY 1 ORDER BY 1""",
        'an_names': f"""WITH {base},
x AS (
  SELECT symbol, any_value(sector) AS sector, count(*) FILTER (WHERE cls = 'up') AS up,
         count(*) FILTER (WHERE cls = 'down') AS down, count(*) AS n, max(d) AS last,
         arg_max(firm || ': ' || coalesce(from_grade || ' → ', '') || coalesce(to_grade, cls), graded_at)
           FILTER (WHERE cls IN ('up', 'down')) AS latest,
         round(median(pt_chg), 4) AS pt_med
  FROM m GROUP BY 1)
(SELECT 'up' AS side, * FROM x WHERE up > 0 ORDER BY up DESC, up - down DESC, symbol LIMIT 10)
UNION ALL
(SELECT 'down', * FROM x WHERE down > 0 ORDER BY down DESC, down - up DESC, symbol LIMIT 10)""",
        'an_meta': f"""WITH {base}
SELECT (SELECT mx FROM ao) AS asof, count(*) AS n30, count(DISTINCT symbol) AS names30, count(DISTINCT firm) AS firms30,
       count(*) FILTER (WHERE cls = 'up') AS up30, count(*) FILTER (WHERE cls = 'down') AS down30,
       round(median(pt_chg), 4) AS pt_med30
FROM m""",
    }


def analyst_rows() -> str:
    """The rating changes as a SQL table expression over the gold table lake.analyst_actions: symbol (as Yahoo filed
    it), graded_at, firm, d, cls (Yahoo's action code: up, down, init, main, reit), from_grade, to_grade, pt, prior_pt,
    pt_chg."""
    return """(
  SELECT symbol, graded_at, firm, graded_at::DATE AS d, lower(source_action) AS cls, from_grade, to_grade,
         price_target AS pt, prior_price_target AS prior_pt, pt_change_pct AS pt_chg
  FROM lake.analyst_actions)"""


def _analysts(q) -> dict:
    src = analyst_rows()
    sq = _analyst_sqls(src)
    return {k: q(v) for k, v in sq.items()}


# ------------------------------------------------------------------------------------------- news

NEWS_DAILY_SQL = """
WITH n AS (
  SELECT DISTINCT id, (created_at AT TIME ZONE 'America/New_York')::DATE AS d, created_at AT TIME ZONE 'America/New_York' AS ts
  FROM lake.silver.news WHERE created_at >= current_date - INTERVAL 400 DAY),
lim AS (SELECT CASE WHEN hour(max(ts)) >= 20 THEN max(d) ELSE max(d) - 1 END AS last_full FROM n),
c AS (SELECT d, count(*) AS n FROM n, lim WHERE d <= lim.last_full GROUP BY 1),
y AS (SELECT d, n, round(avg(n) OVER (ORDER BY d RANGE BETWEEN INTERVAL 6 DAY PRECEDING AND CURRENT ROW), 1) AS avg7
      FROM c QUALIFY d > (SELECT max(d) FROM c) - INTERVAL 365 DAY),
wd AS (SELECT d, n, row_number() OVER (ORDER BY d) AS i FROM y WHERE isodow(d) <= 5),
-- a collection level break: the median of the next 10 weekdays is at least 2x (or at most half) the prior 40
br AS (
  SELECT d, n, median(n) OVER (ORDER BY i ROWS BETWEEN CURRENT ROW AND 9 FOLLOWING) AS a,
         count(*) OVER (ORDER BY i ROWS BETWEEN CURRENT ROW AND 9 FOLLOWING) AS na,
         median(n) OVER (ORDER BY i ROWS BETWEEN 40 PRECEDING AND 1 PRECEDING) AS b,
         count(*) OVER (ORDER BY i ROWS BETWEEN 40 PRECEDING AND 1 PRECEDING) AS nb
  FROM wd),
f AS (SELECT d FROM br WHERE na = 10 AND nb = 40 AND ((a >= 2 * b AND n >= 2 * b) OR (a <= 0.5 * b AND n <= 0.5 * b))),
k AS (SELECT min(d) AS brk FROM f WHERE d >= (SELECT max(d) FROM f) - 14)   -- the first day of the newest run
SELECT y.d AS date, y.n, y.avg7, k.brk AS level_break,
       round(avg(y.n) FILTER (WHERE y.d >= coalesce(k.brk, DATE '1900-01-01')) OVER (), 1) AS avg_base
FROM y, k ORDER BY y.d"""


def _news_rank_sql(src: str) -> str:
    """This week (the last 5 sessions through the newest priced session) vs the 12 five-session blocks before it, on
    each ticker's share of all mentions in a block (so a change in how many articles are collected cancels out);
    std over the 12 blocks with zero-mention blocks included, floored at one mention of an average block."""
    return f"""
WITH s AS (
  SELECT trade_date, row_number() OVER (ORDER BY trade_date DESC) AS k FROM lake.sessions
  WHERE trade_date <= (SELECT max(trade_date) FROM lake.market_regime_daily) QUALIFY k <= 65),
blk AS (SELECT trade_date, (k - 1) // 5 AS b FROM s),
x AS (
  SELECT c.symbol, blk.b, sum(c.n)::BIGINT AS n FROM {src} c JOIN blk ON blk.trade_date = c.session_date
  WHERE c.session_date >= (SELECT min(trade_date) FROM blk) GROUP BY 1, 2),
tot AS (SELECT b, sum(n) AS t FROM x GROUP BY 1),
base AS (SELECT avg(t) FILTER (WHERE b > 0) AS t_avg, any_value(t) FILTER (WHERE b = 0) AS t_wk FROM tot),
z AS (
  SELECT symbol, sum(n) FILTER (WHERE b = 0) AS wk, sum(n / t) FILTER (WHERE b = 0) AS sh,
         coalesce(sum(n / t) FILTER (WHERE b > 0), 0) / 12.0 AS sh_avg,
         coalesce(sum((n / t) * (n / t)) FILTER (WHERE b > 0), 0) AS ss
  FROM x JOIN tot USING (b) GROUP BY 1 HAVING wk > 0),
rk AS (
  SELECT symbol, wk, sh_avg * base.t_wk AS expected,
         (sh - sh_avg) / greatest(sqrt(greatest(ss - 12 * sh_avg * sh_avg, 0) / 11), 1 / base.t_avg) AS zscore,
         sh / nullif(sh_avg, 0) AS ratio
  FROM z, base),
o AS (
  SELECT *, row_number() OVER (ORDER BY wk DESC, symbol) AS rk_n,
         row_number() OVER (ORDER BY CASE WHEN wk >= {NEWS_MIN_MENTIONS} THEN zscore END DESC NULLS LAST, symbol) AS rk_z
  FROM rk)
SELECT symbol, wk, round(expected, 1) AS expected, round(zscore, 2) AS z, round(ratio, 2) AS ratio, rk_n, rk_z,
       (SELECT min(trade_date) FROM blk WHERE b = 0) AS wk_from, (SELECT max(trade_date) FROM blk WHERE b = 0) AS wk_to,
       (SELECT count(*) FROM z) AS names
FROM o WHERE rk_n <= 25 OR rk_z <= 15 ORDER BY wk DESC"""


def _headlines_sql(symbols, wk_from: str, wk_to: str) -> str:
    """The two newest headlines (text only) of this week's articles per symbol, from the narrow articles only (at
    most NEWS_MAX_SYMBOLS tickers). created_at is the filter that reaches the news scan; session_date (from an ASOF
    join inside lake.news_symbols) is at most a few days after created_at, so the window holds the whole week."""
    lst = ','.join(_lit(s) for s in sorted(set(symbols))) or "''"
    return f"""
WITH a AS (
  SELECT id, current_symbol AS symbol, any_value(session_date) AS session_date, any_value(created_at) AS created_at
  FROM lake.news_symbols
  WHERE created_at >= DATE '{wk_from}' - INTERVAL 10 DAY AND created_at < DATE '{wk_to}' + INTERVAL 2 DAY
    AND current_symbol IS NOT NULL GROUP BY 1, 2),
ids AS (
  SELECT id, symbol, created_at FROM a
  WHERE symbol IN ({lst}) AND session_date BETWEEN DATE '{wk_from}' AND DATE '{wk_to}'
    AND id IN (SELECT id FROM a GROUP BY 1 HAVING count(*) <= {NEWS_MAX_SYMBOLS})
  QUALIFY row_number() OVER (PARTITION BY symbol ORDER BY created_at DESC, id DESC) <= 2),
h AS (SELECT id, any_value(headline) AS headline FROM lake.silver.news
      WHERE created_at >= DATE '{wk_from}' - INTERVAL 7 DAY AND id IN (SELECT id FROM ids) GROUP BY 1)
SELECT ids.symbol, list(h.headline ORDER BY ids.created_at DESC) AS headlines FROM ids JOIN h USING (id) GROUP BY 1"""


# the week's price move per ranked ticker: last close in the week vs the last close before it
NEWS_MOVE_SQL = """
SELECT t.* EXCLUDE (wk_from, wk_to, names), h.headlines,
       round(arg_max(p.close_adj, p.trade_date) FILTER (WHERE p.trade_date <= t.wk_to)
             / arg_max(p.close_adj, p.trade_date) FILTER (WHERE p.trade_date < t.wk_from) - 1, 4) AS move
FROM t LEFT JOIN px p USING (symbol) LEFT JOIN h USING (symbol) GROUP BY ALL ORDER BY t.wk DESC"""


def news_counts() -> str:
    """Narrow mentions per (session, ticker) as a SQL table expression over the gold table lake.news_mentions_daily:
    session_date, symbol, n = articles tagging at most NEWS_MAX_SYMBOLS tickers."""
    return """(
  SELECT session_date, ticker AS symbol, articles - broadcast_articles AS n
  FROM lake.news_mentions_daily WHERE articles > broadcast_articles)"""


def _news_tickers(q):
    t = q(_news_rank_sql(news_counts()))
    if t.empty:
        return t, None, None, 0
    lo, hi = pd.Timestamp(t['wk_from'].iloc[0]), pd.Timestamp(t['wk_to'].iloc[0])
    px = q(_px_sql(t['symbol'], f'{lo - pd.Timedelta(days=10):%Y-%m-%d}'))
    h = q(_headlines_sql(t.loc[t.rk_z <= 8, 'symbol'], f'{lo:%Y-%m-%d}', f'{hi:%Y-%m-%d}'))
    return q(NEWS_MOVE_SQL, t=t, px=px, h=h), lo, hi, int(t['names'].iloc[0])


# ------------------------------------------------------------------------------------------- build

def build(q=data.q) -> dict:
    t0 = time.time()
    res, timings = market.parallel({
        'insider': lambda: _insider(q),
        'analysts': lambda: _analysts(q),
        'news_daily': NEWS_DAILY_SQL,
        'news_tickers': lambda: _news_tickers(q),
        'asof': "SELECT max(trade_date) AS d FROM lake.market_regime_daily",
        'cboe': lambda: market_cboe.subset(q, ('EQUITY', 'TOTAL'), oi=False),
    }, q)
    ins, an = res['insider'], res['analysts']
    an_meta = an['an_meta'].iloc[0].to_dict() if len(an['an_meta']) else {}
    nt, wk_from, wk_to, names = res['news_tickers']
    return {
        **market.meta(t0, timings, res['asof']['d'].iloc[0]),
        'insider': {
            'data_end': ins['data_end'],
            'weeks': market.cols(ins['series']),
            'clusters': [{**r, 'titles': list(r['titles']) if r.get('titles') is not None
                          and not isinstance(r['titles'], float) else []} for r in market.records(ins['clusters'])],
            'plan_start': PLAN_START,
            'params': {'min_insiders': CLUSTER_MIN_INSIDERS, 'window_days': CLUSTER_WINDOW_DAYS,
                       'lookback_days': CLUSTER_LOOKBACK_DAYS, 'min_usd': CLUSTER_MIN_USD, 'start': INSIDER_START},
        },
        'analysts': {
            **an_meta, 'days': ANALYST_DAYS,
            'sectors': market.records(an['an_sector']),
            'weekly': market.cols(an['an_weekly']),
            'names': market.records(an['an_names']),
        },
        'news': {
            'daily': market.cols(res['news_daily'], ['date', 'n', 'avg7']),
            'level_break': res['news_daily']['level_break'].iloc[0] if len(res['news_daily']) else None,
            'avg_base': res['news_daily']['avg_base'].iloc[0] if len(res['news_daily']) else None,
            'tickers': [{**r, 'headlines': list(r['headlines']) if hasattr(r['headlines'], '__len__')
                         and not isinstance(r['headlines'], str) else []} for r in market.records(nt)],
            'week_from': wk_from, 'week_to': wk_to, 'names': names,
            'max_symbols': NEWS_MAX_SYMBOLS, 'min_mentions': NEWS_MIN_MENTIONS,
        },
        'cboe_pc': res['cboe'],
    }
