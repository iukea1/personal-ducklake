"""Market tab `events` (GET /api/market/events): the Treasury curve, yields and slope history, upcoming macro
releases (FOMC/CPI/NFP), S&P 500 moves on event days vs normal days, and what SPY options price for the next release.

Shared SQL lives in optlab/market.py. Everything here is computed in DuckDB; Python only reshapes.

Event-day moves (MOVES_SQL, then aggregated with q(..., d=frame)):
  SPX close-to-close returns (lake.silver.index_prices) from 2016 (lake.macro_events coverage). Each release maps to
  the first session on or after its date (ASOF): CPI/NFP come out at 08:30 ET, before the open, and scheduled FOMC
  decisions at 14:00 ET, before the 16:00 close, so that session's close-to-close return holds the reaction. Releases
  on a market holiday (Good Friday payrolls) land on the next session. Unscheduled FOMC actions (2019-10, 2020, 2025-08)
  are left out of the FOMC group and out of the normal days. Normal = sessions with none of the three releases.

What's priced (PRICED_SQL): the ATM straddle (strike nearest the spot, both legs with a bar) of every SPY expiry in
  the next 30 days on the newest option session, as an expected absolute move straddle / spot. The next release maps
  to the first expiry on or after its session (E, n sessions away). sigma = move / sqrt(2/pi). Event-only:
  sigma_event^2 = sigma_E^2 - (n - 1) * sigma_normal^2, with sigma_normal either from the term structure (forward
  variance per session between E and the last expiry F at most 5 sessions later and before the following release) or
  from SPX realized vol over the last 20 normal sessions. Shown as an expected absolute move, sqrt(2/pi) * sigma_event.

Earnings season (payload `earnings`, added 2026-12-06; _earnings(), memoized; SEC rows cached with market_cache.keyed
  'earnings_sec_first' on the view's newest accepted_at and row count):
  weekly    per ISO week of the reaction session, 2016 on: `sec` = issuers whose first 8-K Item 2.02 of the quarter
            (lake.earnings_releases_sec, as filed, delisted issuers included; a second release within 30 days is
            dropped; issuers with a lake price symbol at the filing) reacts that week; `yahoo` = symbols with a
            lake.earnings_latest reaction session that week (past weeks); `yahoo_scheduled` = Yahoo's dates for this
            week and the next 8. Separate labelled series, never merged.
  coverage  S&P 500 members (lake.sp500_membership: current, and former ones that left in 2017 or later): share with
            any 2016+ SEC release (by CIK or symbol) and any Yahoo date, and the median releases per member.
  upcoming  current members with a Yahoo reaction session in the next EARN_AHEAD_DAYS days after the newest session,
            next to SEC's history for the same CIK: last release, usual timing (mode of the last 4), and Yahoo date
            minus the cadence estimate (last release + median gap of the last 8; NULL when the last release is within
            30 days of the Yahoo date, i.e. already filed). Per row also (earn_now_sql, added 2026-12-06):
            priced now  the method of the gold lake.earnings_move (stock_lake/gold/earnings_move.py) on the symbol's
                        newest option session in lake.option_bars_clean (ticker = the stock symbol, class-share roots
                        mapped, adjusted and index roots out): the earliest expiration on or after y_next with a call
                        and a put that both traded (close > 0) at one strike within 10% of spot (prices_adjusted.close,
                        traded bars), the strike nearest spot (ties: lower); now_move = straddle / spot,
                        now_sessions = sessions after the option session up to y_next (1 = the day before).
            history     lake.earnings_move counted as lake.earnings_move_stats counts it (implied and realized move
                        present, expiry <= 7 days after the reaction session): n, median implied, median realized,
                        median move_ratio (realized / implied per event), share exceeded, last reaction session.
                        A share class without rows of its own (GOOGL: earnings_move files Alphabet under GOOG) reads
                        the issuer's symbol (same CIK in silver.issuer_ticker_map); hist_symbol says whose.
            History's implied move is taken the session before the reaction; "priced now" is taken now_sessions
            earlier and holds those sessions' ordinary variance too, so it reads high against history until the
            day before. Option prices are bar closes (last trades), not quotes.

PANELS (optlab/market_panels.py badges): no panel here has a study that tested it as a trade signal (verdict None).
The "priced for the next release" straddle reads SPY bars in silver.option_bars; its freshness uses option_volume
(option_volume_daily, built from the same bars), the closest daily option-bar source.
"""
from __future__ import annotations

import time

import pandas as pd

from optlab import data, market, market_cache

HISTORY_COLS = ['date', 'r_3m', 'r_2y', 'r_10y', 'slope_10y_2y', 'slope_10y_3m']
START = '2016-01-01'          # macro_events coverage starts 2016-01-08 (NFP), CPI 01-20, FOMC 01-27
SPY_CF = "contract >= 'SPY0' AND contract < 'SPY:' AND underlying = 'SPY'"   # the contract-range filter (DEBUGGING §1)
ABS_MEAN = 0.7978845608       # sqrt(2/pi): E|X| / sigma for a normal move

PANELS = {
    'rates': {'sources': ['rates', 'macro'], 'study': None},
    'event_moves': {'sources': ['index_prices', 'macro'], 'study': None},
    'priced_release': {'sources': ['option_volume', 'prices', 'index_prices', 'macro'], 'study': None},
    'earnings_weekly': {'sources': ['earnings_sec', 'earnings_yahoo'], 'study': None},
    'earnings_upcoming': {'sources': ['earnings_yahoo', 'earnings_sec', 'earnings_move', 'option_volume', 'sp500'],
                          'study': None},
}

# one row per (session, group): SPX close-to-close return on CPI / FOMC / NFP sessions and on normal sessions
MOVES_SQL = f"""
WITH px AS (
  SELECT trade_date, close / lag(close) OVER (ORDER BY trade_date) - 1 AS r
  FROM lake.silver.index_prices WHERE symbol = 'SPX' AND close > 0 AND trade_date >= DATE '{START}' - INTERVAL 10 DAY),
ev AS (
  SELECT e.event_type, coalesce(e.detail, '') ILIKE 'unscheduled%' AS unsched, s.trade_date
  FROM lake.macro_events e ASOF JOIN (SELECT trade_date FROM px) s ON e.event_date <= s.trade_date),
g AS (
  SELECT DISTINCT trade_date, event_type AS grp FROM ev WHERE NOT unsched
  UNION ALL
  SELECT trade_date, 'Normal' FROM px WHERE trade_date NOT IN (SELECT trade_date FROM ev))
SELECT g.trade_date, g.grp, px.r, abs(px.r) AS a
FROM g JOIN px USING (trade_date) WHERE px.r IS NOT NULL AND g.trade_date >= DATE '{START}'
ORDER BY g.trade_date, g.grp"""

# summary per (period, group), on the registered frame d
STATS_SQL = """
WITH p AS (SELECT 'all' AS period, * FROM d UNION ALL
           SELECT '2y', * FROM d WHERE trade_date > (SELECT max(trade_date) FROM d) - INTERVAL 2 YEAR),
s AS (SELECT period, grp, count(*) AS n, min(trade_date) AS since, median(a) AS med, avg(a) AS mean,
             avg((a > 0.01)::INT) AS share_1pct, avg(r) AS mean_signed
      FROM p GROUP BY ALL)
SELECT s.period, s.grp, s.n, s.since, round(s.med, 5) AS med, round(s.mean, 5) AS mean,
       round(s.share_1pct, 4) AS share_1pct, round(s.mean_signed, 5) AS mean_signed,
       round(s.med / nn.med, 3) AS ratio_med, round(s.mean / nn.mean, 3) AS ratio_mean
FROM s JOIN s nn ON nn.period = s.period AND nn.grp = 'Normal'
ORDER BY s.period, list_position(['CPI', 'FOMC', 'NFP', 'Normal'], s.grp)"""

# rolling 2-year median |move| per group: on each event session; normal days sampled at each month's last session
ROLL_SQL = """
WITH r AS (
  SELECT trade_date, grp, median(a) OVER w AS med, count(*) OVER w AS n
  FROM d WINDOW w AS (PARTITION BY grp ORDER BY trade_date RANGE BETWEEN INTERVAL 730 DAY PRECEDING AND CURRENT ROW))
SELECT trade_date AS date, grp, round(med, 5) AS med, n FROM r
WHERE trade_date >= (SELECT min(trade_date) FROM d) + INTERVAL 2 YEAR
QUALIFY grp <> 'Normal' OR row_number() OVER (PARTITION BY grp, date_trunc('month', trade_date) ORDER BY trade_date DESC) = 1
ORDER BY grp, trade_date"""

# |move| distribution: share of each group's days per 0.25% bucket (last bucket = 3%+), all history and last 2 years
DIST_SQL = """
WITH p AS (SELECT 'all' AS period, * FROM d UNION ALL
           SELECT '2y', * FROM d WHERE trade_date > (SELECT max(trade_date) FROM d) - INTERVAL 2 YEAR),
b AS (SELECT period, grp, least(floor(a / 0.0025), 12)::INT AS bin FROM p)
SELECT period, grp, bin, round(count(*) / sum(count(*)) OVER (PARTITION BY period, grp), 4) AS share
FROM b GROUP BY period, grp, bin ORDER BY period, grp, bin"""

# the latest event sessions with their signed move
RECENT_SQL = """
SELECT trade_date AS date, grp, round(r, 5) AS r FROM d WHERE grp <> 'Normal' ORDER BY trade_date DESC, grp LIMIT 9"""

# SPX realized vol over the last 20 normal sessions (daily sigma, RMS of returns)
RV_SQL = """
SELECT sqrt(avg(r * r)) AS sigma, min(trade_date) AS since, max(trade_date) AS through, count(*) AS n
FROM (SELECT * FROM d WHERE grp = 'Normal' ORDER BY trade_date DESC LIMIT 20)"""

# ATM SPY straddles per expiry (next 30 days) on the newest option session, the next release and its expiry
PRICED_SQL = f"""
WITH ao AS (
  SELECT max(trade_date) AS d FROM lake.silver.option_bars WHERE {SPY_CF} AND trade_date >= current_date - 14),
spot AS (
  SELECT p.close AS s FROM lake.prices_adjusted p, ao
  WHERE p.symbol = 'SPY' AND p.trade_date = ao.d),
b AS (
  SELECT o.expiration, o.strike, sum(o.close) FILTER (WHERE o.kind = 'C') AS c, sum(o.close) FILTER (WHERE o.kind = 'P') AS p
  FROM lake.silver.option_bars o, ao
  WHERE {SPY_CF} AND o.trade_date = ao.d AND o.expiration > ao.d AND o.expiration <= ao.d + 30 AND o.close > 0
  GROUP BY ALL HAVING count(DISTINCT o.kind) = 2),
atm AS (
  SELECT expiration, arg_min(strike, abs(strike - spot.s)) AS strike, arg_min(c + p, abs(strike - spot.s)) AS straddle,
         any_value(spot.s) AS spot
  FROM b, spot GROUP BY expiration),
ex AS (
  SELECT a.*, (SELECT count(*) FROM lake.sessions s, ao WHERE s.trade_date > ao.d AND s.trade_date <= a.expiration) AS n,
         a.straddle / a.spot AS move, power(a.straddle / a.spot / {ABS_MEAN}, 2) AS var
  FROM atm a),
rel AS (
  SELECT e.event_date, e.event_type, e.event_time_et, e.detail, s.trade_date AS session,
         row_number() OVER (ORDER BY e.event_date, e.event_type) AS k
  FROM lake.macro_events e ASOF JOIN lake.sessions s ON e.event_date <= s.trade_date, ao
  WHERE e.event_date > ao.d AND coalesce(e.detail, '') NOT ILIKE 'unscheduled%'),
nx AS (SELECT * FROM rel WHERE k = 1),
nx2 AS (SELECT min(rel.session) AS session FROM rel, nx WHERE rel.session > nx.session),
e AS (SELECT ex.* FROM ex, nx WHERE ex.expiration >= nx.session ORDER BY ex.expiration LIMIT 1),
f AS (SELECT ex.* FROM ex, e, nx2 WHERE ex.expiration > e.expiration AND ex.n - e.n <= 5
        AND (nx2.session IS NULL OR ex.expiration < nx2.session) ORDER BY ex.expiration DESC LIMIT 1)
SELECT ao.d AS asof, nx.event_date, nx.event_type, nx.event_time_et, nx.detail, nx.session,
       (SELECT count(*) FROM lake.sessions s WHERE s.trade_date > ao.d AND s.trade_date <= nx.session) AS sess_to_event,
       e.expiration AS e_exp, e.n AS e_n, e.strike AS e_strike, e.straddle AS e_straddle, e.spot, e.move AS e_move, e.var AS e_var,
       f.expiration AS f_exp, f.n AS f_n, f.var AS f_var,
       (f.var - e.var) / nullif(f.n - e.n, 0) AS var_norm_ts
FROM ao, nx LEFT JOIN e ON TRUE LEFT JOIN f ON TRUE"""

# the straddle term structure on the same session: per expiry and the forward implied move per session
TERM_SQL = f"""
WITH ao AS (
  SELECT max(trade_date) AS d FROM lake.silver.option_bars WHERE {SPY_CF} AND trade_date >= current_date - 14),
spot AS (SELECT p.close AS s FROM lake.prices_adjusted p, ao WHERE p.symbol = 'SPY' AND p.trade_date = ao.d),
b AS (
  SELECT o.expiration, o.strike, sum(o.close) FILTER (WHERE o.kind = 'C') AS c, sum(o.close) FILTER (WHERE o.kind = 'P') AS p
  FROM lake.silver.option_bars o, ao
  WHERE {SPY_CF} AND o.trade_date = ao.d AND o.expiration > ao.d AND o.expiration <= ao.d + 30 AND o.close > 0
  GROUP BY ALL HAVING count(DISTINCT o.kind) = 2),
atm AS (SELECT expiration, arg_min(c + p, abs(strike - spot.s)) / any_value(spot.s) AS move FROM b, spot GROUP BY expiration),
x AS (
  SELECT a.expiration, a.move, power(a.move / {ABS_MEAN}, 2) AS var,
         (SELECT count(*) FROM lake.sessions s, ao WHERE s.trade_date > ao.d AND s.trade_date <= a.expiration) AS n
  FROM atm a)
SELECT expiration AS date, n, round(move, 5) AS move,
       round({ABS_MEAN} * sqrt(greatest(var - coalesce(lag(var) OVER o, 0), 0) / nullif(n - coalesce(lag(n) OVER o, 0), 0)), 5) AS fwd_move
FROM x WINDOW o AS (ORDER BY expiration) ORDER BY expiration"""

# VIX9D / VIX on the newest session and its place in the past year (a short-dated event premium gauge)
VIX9_SQL = """
WITH r AS (SELECT trade_date, vix9d / nullif(vix, 0) AS x FROM lake.market_regime_daily WHERE vix9d > 0 AND vix > 0
           QUALIFY row_number() OVER (ORDER BY trade_date DESC) <= 252)
SELECT arg_max(x, trade_date) AS last, max(trade_date) AS date, avg((x <= (SELECT arg_max(x, trade_date) FROM r))::INT) AS pct,
       median(x) AS med FROM r"""


# the event-only estimates on the PRICED_SQL row p and the realized-normal row rv (registered frames)
PRICED_FINAL_SQL = f"""
WITH x AS (
  SELECT p.*, rv.sigma * rv.sigma AS var_rv, rv.since AS rv_since, rv.through AS rv_through,
         CASE WHEN p.var_norm_ts > 0 THEN p.var_norm_ts END AS var_ts
  FROM p, rv),
y AS (
  SELECT *, CASE WHEN e_var - (e_n - 1) * var_ts > 0 THEN {ABS_MEAN} * sqrt(e_var - (e_n - 1) * var_ts) END AS event_ts,
         CASE WHEN e_var - (e_n - 1) * var_rv > 0 THEN {ABS_MEAN} * sqrt(e_var - (e_n - 1) * var_rv) END AS event_rv,
         {ABS_MEAN} * sqrt(var_ts) AS normal_ts, {ABS_MEAN} * sqrt(var_rv) AS normal_rv
  FROM x)
SELECT "asof", event_date, event_type, event_time_et, detail, session, sess_to_event, e_exp, e_n, e_strike, e_straddle,
       spot, round(e_move, 5) AS e_move, f_exp, f_n, round(normal_ts, 5) AS normal_ts, round(normal_rv, 5) AS normal_rv,
       round(event_ts, 5) AS event_ts, round(event_rv, 5) AS event_rv, round(event_ts / normal_ts, 3) AS ratio_ts,
       rv_since, rv_through
FROM y"""


# ------------------------------------------------------------------------------------------- earnings season
# lake.earnings_releases_sec (SEC 8-K Item 2.02 as filed, every issuer incl. delisted, 2016+ with a point-in-time
# symbol) next to Yahoo's calendar (lake.earnings_latest), each its own labelled series; see the module docstring.

EARN_START = '2016-01-01'
EARN_AHEAD_DAYS = 14
EARN_VERSION = '2'
# the first release per issuer-quarter (a second 2.02 8-K within 30 days is a pre-announcement or update), every
# filer (symbol NULL when the CIK maps to no priced symbol); cached as frame `sec` (sec_rows())
SEC_ROWS_SQL = f"""SELECT issuer_cik, symbol, reaction_session, timing FROM lake.earnings_releases_sec
  WHERE reaction_session >= DATE '{EARN_START}' AND coalesce(days_since_prev, 999) >= 30"""
_SEC_FIRST = 'SELECT issuer_cik, symbol, reaction_session::DATE AS reaction_session, timing FROM sec'


def sec_rows(q=data.q):
    """SEC_ROWS_SQL's rows, cached with market_cache.keyed on the view's newest accepted_at and row count."""
    k = q("SELECT max(accepted_at)::VARCHAR AS d, count(*) AS n FROM lake.earnings_releases_sec")
    return market_cache.keyed('earnings_sec_first', f'{k.d.iloc[0]}/{int(k.n.iloc[0])}', lambda: q(SEC_ROWS_SQL),
                              version=EARN_VERSION)

EARN_WEEKLY_SQL = f"""
WITH l AS (SELECT max(trade_date) AS d FROM lake.market_regime_daily),
s AS (SELECT date_trunc('week', reaction_session)::DATE AS week, count(DISTINCT issuer_cik) AS sec
      FROM ({_SEC_FIRST}) WHERE symbol IS NOT NULL GROUP BY 1),
y AS (SELECT date_trunc('week', reaction_session)::DATE AS week, count(DISTINCT symbol) AS yahoo
      FROM lake.earnings_latest WHERE reaction_session >= DATE '{EARN_START}' GROUP BY 1)
SELECT week AS date, s.sec, CASE WHEN week <= (SELECT d FROM l) THEN y.yahoo END AS yahoo,
       CASE WHEN week + 6 > (SELECT d FROM l) THEN y.yahoo END AS yahoo_scheduled
FROM s FULL JOIN y USING (week)
WHERE week <= (SELECT d FROM l) + INTERVAL 56 DAY ORDER BY 1"""

# S&P 500 members (lake.sp500_membership: current, and former ones that left in 2017 or later): share with any
# 2016+ release in each source, and the median releases per member
EARN_COVERAGE_SQL = f"""
WITH m AS (SELECT prices_symbol AS symbol, cik, end_date IS NULL AS current FROM lake.sp500_membership
           WHERE end_date IS NULL OR end_date >= DATE '2017-01-01'),
sc AS (SELECT issuer_cik, count(*) AS n FROM ({_SEC_FIRST}) GROUP BY 1),
ss AS (SELECT symbol, count(*) AS n FROM ({_SEC_FIRST}) GROUP BY 1),
y AS (SELECT symbol, count(*) AS n FROM lake.earnings_latest
      WHERE reaction_session >= DATE '{EARN_START}' AND reaction_session <= current_date GROUP BY 1)
SELECT CASE WHEN current THEN 'current' ELSE 'former' END AS members, count(*) AS n,
       round(avg((coalesce(sc.n, ss.n) IS NOT NULL)::INT), 4) AS sec_share, round(avg((y.n IS NOT NULL)::INT), 4) AS yahoo_share,
       median(coalesce(sc.n, ss.n)) AS sec_med, median(y.n) AS yahoo_med
FROM m LEFT JOIN sc ON sc.issuer_cik = m.cik LEFT JOIN ss ON ss.symbol = m.symbol LEFT JOIN y ON y.symbol = m.symbol
GROUP BY 1 ORDER BY 1"""

# current S&P 500 members with a Yahoo date in the next EARN_AHEAD_DAYS days, next to SEC's history for the same
# issuer: the last 8-K release, its usual timing (most common of the last 4) and the cadence estimate (the last
# reaction session + the median gap of the last 8, as market_ideas.next_earnings)
EARN_UPCOMING_SQL = f"""
WITH l AS (SELECT max(trade_date) AS d FROM lake.sessions WHERE trade_date <= current_date),
m AS (SELECT prices_symbol AS symbol, cik, name FROM lake.sp500_membership WHERE end_date IS NULL),
y AS (SELECT symbol, min(reaction_session) AS y_next, arg_min(timing, reaction_session) AS y_timing
      FROM lake.earnings_latest, l
      WHERE symbol IN (SELECT symbol FROM m) AND reaction_session > l.d
        AND reaction_session <= l.d + INTERVAL {EARN_AHEAD_DAYS} DAY GROUP BY 1),
s AS (SELECT issuer_cik, reaction_session, timing,
             reaction_session - lag(reaction_session) OVER (PARTITION BY issuer_cik ORDER BY reaction_session) AS gap,
             row_number() OVER (PARTITION BY issuer_cik ORDER BY reaction_session DESC) AS k
      FROM ({_SEC_FIRST}) WHERE issuer_cik IN (SELECT cik FROM m)),
sx AS (SELECT issuer_cik, max(reaction_session) AS sec_last, mode(timing) FILTER (WHERE k <= 4) AS sec_timing,
              max(reaction_session) + CAST(median(gap) FILTER (WHERE k <= 8) AS INTEGER) AS sec_cadence
       FROM s GROUP BY 1)
SELECT y.symbol, m.name, y.y_next, y.y_timing, sx.sec_last, sx.sec_timing, sx.sec_cadence,
       CASE WHEN sx.sec_last < y.y_next - 30 THEN y.y_next - sx.sec_cadence END AS diff_days
FROM y JOIN m USING (symbol) LEFT JOIN sx ON sx.issuer_cik = m.cik ORDER BY y.y_next, y.symbol"""


# Per symbol: the implied vs realized history in lake.earnings_move, counted as the lake.earnings_move_stats view
# counts (both moves present, straddle expiry at most 7 days after the reaction session). Also read by market_ideas.
HIST_MIN_N = 6                # fewer counted events: "n too small" (as earnings_move_stats' doc: >= 6 before ranking)


def _lst(xs) -> str:
    return ','.join("'" + str(x).replace("'", "''") + "'" for x in sorted(set(xs))) or "''"


def earnings_hist_sql(symbols) -> str:
    """Per symbol: its own lake.earnings_move rows, else (another share class, GOOGL -> GOOG) the rows of the
    issuer's symbol (same issuer_cik via silver.issuer_ticker_map) with the most counted events; hist_symbol says
    whose. Counted as lake.earnings_move_stats counts: both moves present, expiry <= 7 days after the reaction."""
    syms = _lst(symbols)
    return f"""WITH e AS (
  SELECT * FROM lake.earnings_move
  WHERE implied_move IS NOT NULL AND realized_move IS NOT NULL AND days_past_reaction <= 7),
w AS (SELECT unnest([{syms}]) AS want),
ik AS (SELECT DISTINCT replace(ticker, '-', '.') AS want, issuer_cik FROM lake.silver.issuer_ticker_map
       WHERE replace(ticker, '-', '.') IN ({syms})),
m AS (
  SELECT w.want, e.* FROM w JOIN e ON e.symbol = w.want
  UNION ALL
  SELECT w.want, e.* FROM w JOIN ik USING (want) JOIN e ON e.issuer_cik = ik.issuer_cik
  WHERE NOT EXISTS (SELECT 1 FROM e x WHERE x.symbol = w.want)),
g AS (
  SELECT want, symbol AS hist_symbol, count(*) AS hist_n, median(implied_move) AS hist_implied,
    median(realized_move) AS hist_realized, median(move_ratio) AS hist_ratio, avg(exceeded::INTEGER) AS hist_exceeded,
    max(reaction_session) AS hist_last
  FROM m GROUP BY ALL)
SELECT want AS symbol, * EXCLUDE (want) FROM g
QUALIFY row_number() OVER (PARTITION BY want ORDER BY hist_n DESC, hist_symbol) = 1"""


NOW_MAX_GAP = 0.10            # straddle strike within 10% of spot (earnings_move.MAX_STRIKE_GAP)
NOW_LOOKBACK = 10             # calendar days of option bars searched for the symbol's newest option session


def earn_now_sql(symbols, last: str) -> str:
    """The upcoming rows (frame `up`: symbol, y_next) with "priced now" and the earnings_move history. Literal symbol
    and date filters so option_bars_clean and prices_adjusted prune (a subquery filter scans the whole lake)."""
    syms = _lst(symbols)
    lo = f"DATE '{last}' - INTERVAL {NOW_LOOKBACK} DAY"
    return f"""
WITH o AS (
  SELECT ticker AS symbol, session_date, expiration, strike, kind, close FROM lake.option_bars_clean
  WHERE ticker IN ({syms}) AND bar_date >= {lo} AND close > 0 AND NOT is_adjusted AND NOT is_index),
od AS (SELECT symbol, max(session_date) AS opt_date FROM o GROUP BY 1),
px AS (
  SELECT p.symbol, p.close FROM lake.prices_adjusted p JOIN od ON p.symbol = od.symbol AND p.trade_date = od.opt_date
  WHERE p.symbol IN ({syms}) AND p.trade_date >= {lo} AND p.traded AND p.close > 0),
pr AS (
  SELECT o.symbol, o.expiration, o.strike, max(o.close) FILTER (WHERE o.kind = 'C') AS c,
         max(o.close) FILTER (WHERE o.kind = 'P') AS p
  FROM o JOIN od ON o.symbol = od.symbol AND o.session_date = od.opt_date JOIN up ON up.symbol = o.symbol
  WHERE o.expiration >= up.y_next GROUP BY ALL HAVING c IS NOT NULL AND p IS NOT NULL),
k AS (
  SELECT pr.*, x.close AS spot FROM pr JOIN px x USING (symbol) WHERE abs(pr.strike / x.close - 1) <= {NOW_MAX_GAP}
  QUALIFY row_number() OVER (PARTITION BY pr.symbol ORDER BY pr.expiration, abs(pr.strike - x.close), pr.strike) = 1),
h AS ({earnings_hist_sql(symbols)})
SELECT up.*, od.opt_date AS now_date, k.expiration AS now_exp, k.strike AS now_strike,
       round((k.c + k.p) / k.spot, 5) AS now_move,
       CASE WHEN od.opt_date IS NOT NULL THEN (SELECT count(*) FROM lake.sessions s
         WHERE s.trade_date > od.opt_date AND s.trade_date <= up.y_next) END AS now_sessions,
       h.hist_symbol, h.hist_n, round(h.hist_implied, 5) AS hist_implied, round(h.hist_realized, 5) AS hist_realized,
       round(h.hist_ratio, 3) AS hist_ratio, round(h.hist_exceeded, 3) AS hist_exceeded, h.hist_last
FROM up LEFT JOIN od USING (symbol) LEFT JOIN k USING (symbol) LEFT JOIN h USING (symbol)
ORDER BY up.y_next, up.symbol"""


def _earnings(q) -> dict:
    sec = sec_rows(q)
    res, _ = market.parallel({'weekly': lambda: q(EARN_WEEKLY_SQL, sec=sec), 'coverage': lambda: q(EARN_COVERAGE_SQL, sec=sec),
                              'upcoming': lambda: q(EARN_UPCOMING_SQL, sec=sec),
                              'last': "SELECT max(trade_date)::VARCHAR AS d FROM lake.sessions WHERE trade_date <= current_date",
                              'span': lambda: q("SELECT min(reaction_session) AS lo, max(reaction_session) AS hi, "
                                                "count(*) AS n FROM sec WHERE reaction_session <= current_date AND symbol IS NOT NULL", sec=sec)}, q)
    sp = res['span'].iloc[0]
    up = res['upcoming']
    if len(up):
        up = q(earn_now_sql(up.symbol, res['last'].d.iloc[0]), up=up)
    return {'weekly': market.cols(res['weekly']), 'coverage': market.records(res['coverage']),
            'upcoming': market.records(up.astype(object).where(up.notna(), None)),
            'sec_span': {'start': f"{pd.Timestamp(sp.lo):%Y-%m-%d}", 'end': f"{pd.Timestamp(sp.hi):%Y-%m-%d}",
                         'releases': int(sp.n)},
            'ahead_days': EARN_AHEAD_DAYS, 'start': EARN_START, 'hist_min_n': HIST_MIN_N}


def build(q=data.q) -> dict:
    t0 = time.time()
    jobs = {k: (lambda k=k: market.shared(k, q)) for k in ('history', 'curve', 'events')}
    jobs.update({'moves': MOVES_SQL, 'priced': PRICED_SQL, 'term': TERM_SQL, 'vix9': VIX9_SQL,
                 'earnings': lambda: market.memo(('events_earnings',), lambda: _earnings(q))})
    res, timings = market.parallel(jobs, q)
    h = res['history']
    d = res['moves']
    t1 = time.time()
    agg = {k: q(s, d=d) for k, s in (('stats', STATS_SQL), ('roll', ROLL_SQL), ('dist', DIST_SQL),
                                       ('recent', RECENT_SQL), ('rv', RV_SQL))}
    timings['moves_agg'] = round(time.time() - t1, 2)
    stats = market.records(agg['stats'])
    roll = agg['roll']
    pf = q(PRICED_FINAL_SQL, p=res['priced'], rv=agg['rv'])
    ev_type = pf['event_type'].iloc[0] if len(pf) else None
    vix9 = res['vix9'].iloc[0].to_dict() if len(res['vix9']) else {}
    return {
        **market.meta(t0, timings, h['date'].iloc[-1] if len(h) else None),
        'history': market.cols(h, HISTORY_COLS),
        'rates': {'curve': market.records(res['curve'])},
        'events': market.records(res['events']),
        'moves': {
            'through': d['trade_date'].max().strftime('%Y-%m-%d') if len(d) else None,
            'stats': stats,
            'roll': {g: market.cols(roll[roll.grp == g], ['date', 'med']) for g in ('CPI', 'FOMC', 'NFP', 'Normal')},
            'dist': market.records(agg['dist']),
            'recent': market.records(agg['recent']),
        },
        'priced': {
            **(market.records(pf)[0] if len(pf) else {}),
            'hist_2y': next((s for s in stats if s['period'] == '2y' and s['grp'] == ev_type), None),
            'hist_all': next((s for s in stats if s['period'] == 'all' and s['grp'] == ev_type), None),
            'vix9_vix': vix9, 'term': market.records(res['term']),
        },
        'earnings': res['earnings'],
    }
