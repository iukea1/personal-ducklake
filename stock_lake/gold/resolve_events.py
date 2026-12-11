"""Gold: resolve the canonical silver events against raw prices (scripts/derive.py runs this daily).

    events_alpaca ∪ events_yfinance ∪ event_overrides  ->  merge sources  ->  check splits against price jumps
    + splits inferred from prices (gated, corroborated)  ->  price factors  ->  lake.corporate_events
    corporate_events  ->  split_history (eps_quarterly, shares_outstanding read it)
    everything above  ->  lake.data_issues (merged with the previous run: first_seen kept, stale issues resolved)

Each step is a TEMP table on the writer's connection (cheap to time and inspect; see STEPS). Every relation read is
a parameter ({ea}, {prices}, ... see SOURCES): silver by default, temp copies when prototyping on a read-only lake or
local tables in tests. Row conventions are in events.py. Rules, in short:

  merge     same symbol, family (split types / cash types / else event_type), ex_date ±3 days, ratio or amount
            within 2% (cash also within $0.0005, Yahoo's 3-decimal rounding) -> one event; precedence override > alpaca > yfinance; a Yahoo row in the window that
            disagrees stays attached as alt_value (confidence 'conflict', issue source_conflict). ADR dividends:
            Alpaca's 'foreign' amounts are net of withholding, Yahoo's gross, so Alpaca/Yahoo in [0.55, 1] agrees
            (evidence withholding_rate; the net Alpaca amount is applied)
  self      an Alpaca merger of a symbol into itself with a ratio != 1 arrives from events.py as a split; cash paid
            with it stays in evidence (self_merger_cash) and raises an info issue, never a dividend factor
  yahoo     a Yahoo split flagged yahoo_price_factor (non-clean ratio: spin-off or foreign stock dividend) is never
            a share split: it merges only with an Alpaca split-type row it agrees with, else corroborates an Alpaca
            spin_off / stock_dividend within 5 days (evidence yahoo_price_factor), else stays flagged / conflict
            (issue yahoo_nonshare_factor) and out of split_history
  splits    snap to the closest raw jump within 14 days whose size is 1/share_ratio ±25% -> confirmed;
            no bars on a side -> source_only; |ln ratio| < ln 1.3 -> source_only (too small to check);
            no jump in the expected direction -> no_move (flagged); a jump of another size -> conflict, applied
            with the source ratio (or Yahoo's, when Yahoo's matches the jump)
  worse     an applied event (not an override) that leaves its ex-day adjusted move > 45% and bigger than the raw
            move is demoted to flagged / conflict: every split-type event on that bar (issue split_makes_worse), and
            cash / spin-off events whose own factor is material, >= 20% of the price (issue factor_makes_worse).
            What is still worse after that (overrides) is a factor_sanity error
  inferred  raw jump within 5% (log) of a standard ratio, open already at the new level, both levels held 5
            sessions, no recorded split/spin-off within 10 days. inferred_high (applied) needs no disqualifier and
            >= 1 corroboration (ratio >= 5) or >= 2 (ratio < 5); else inferred_low (flagged). Crashes move prices
            DOWN, so forward-split candidates (down moves) face every disqualifier (earnings, bad news, volume
            spike); reverse-split candidates (up moves) skip the volume spike (the x ratio share normalization
            inflates ex-day volume on real reverse splits) and add deal news (acquisition, merger, buyout, ...)
  cash      price_factor = 1 - cash / previous raw close; cash >= P, > $1000, or > 50% of P (not special/ROC) -> flagged
  spin-off  price_factor = 1 - other_ratio * spinco first close (<= 10 days) / P, valid in (0.05, 0.999)
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

import csv
import json
import time
from pathlib import Path

import duckdb

from stock_lake.gold import events
from stock_lake.core import gold_build
from stock_lake.core.lake import typed_batch
from stock_lake.core.sqlparts import RAW_SIP, cum_factor, sql_in

if TYPE_CHECKING:
    from stock_lake.core.lake import Lake

ROOT = Path(__file__).resolve().parents[2]
OVERRIDES_CSV = ROOT / 'overrides' / 'corporate_events.csv'
OVERRIDE_COLUMNS = ('symbol', 'ex_date', 'event_type', 'op', 'share_ratio', 'cash_amount', 'other_symbol',
                    'other_ratio', 'terminal_cash', 'note')
# Relations the SQL reads, by placeholder: silver views/tables (and gold event_overrides). Tests and read-only
# prototypes pass their own mapping (missing keys fall back to these).
SOURCES = {
    'ea': 'lake.silver.events_alpaca', 'ey': 'lake.silver.events_yfinance', 'ov': 'lake.event_overrides',
    'prices': 'lake.silver.prices', 'option_bars': 'lake.silver.option_bars', 'news': 'lake.silver.news',
    'oco': 'lake.silver.option_contract_observations', 'earnings': 'lake.silver.earnings_events',
    'securities': 'lake.silver.securities', 'oss': 'lake.option_split_successors',
}
# Yahoo rounds cash to 3 decimals (AFIF 0.0008 -> 0.001), so a cash difference within that rounding agrees.
YAHOO_CASH_ROUNDING = 0.0005
# Securities whose daily moves are not evidence of a missed event: warrants and rights swing 45% on their own.
WARRANT_RIGHT_NAME = r"'warrant|\bwts?\b|\brights?\b'"

SPLIT_T, CASH_T, TERM_T = sql_in(events.SPLIT_TYPES), sql_in(events.CASH_TYPES), sql_in(events.TERMINAL_TYPES)
# Unrecorded splits must match one of these (forward k:1 and reverse 1:k).
INFER_RATIOS = '[1.5, 2, 2.5, 3, 4, 5, 8, 10, 12, 15, 20, 25, 30, 40, 50, 75, 100, 150, 200, 250, 500, 1000]'
DISQUALIFY_NEWS = 'offering|trial|fda|bankrupt|delist|guidance|downgrade'
DEAL_NEWS = 'acquir|merger|buyout|takeover|tender offer'  # disqualifies up-moves (reverse-split candidates)
SPLIT_NEWS = 'split|consolidation'
# The weakest confidence among applied events decides prices_adjusted.adj_confidence.
CONF_RANK = "CASE {c} WHEN 'override' THEN 1 WHEN 'confirmed' THEN 1 WHEN 'source_only' THEN 2 " \
            "WHEN 'inferred_high' THEN 3 ELSE 4 END"

MACROS = [
    'CREATE OR REPLACE TEMP MACRO lnp(x) AS CASE WHEN x > 0 THEN ln(x) END',
    # ready CSV line for overrides/corporate_events.csv
    '''CREATE OR REPLACE TEMP MACRO ov_line(sym, d, et, op, ratio, cash, note) AS
         concat_ws(',', sym, d::VARCHAR, et, op, coalesce(round(ratio, 6)::VARCHAR, ''), coalesce(cash::VARCHAR, ''),
                   '', '', '', '"' || replace(note, '"', '') || '"')''',
]

# (temp table, SQL). Order matters: later steps read earlier ones.
STEPS = [
  ('px', f'''  -- raw SIP bars with the previous bar and a per-symbol session index
    SELECT symbol, trade_date, open, close, volume, lag(close) OVER w AS prev_close,
      lag(trade_date) OVER w AS prev_date, row_number() OVER w AS n
    FROM {{prices}} WHERE {RAW_SIP} AND close > 0
    WINDOW w AS (PARTITION BY symbol ORDER BY trade_date)'''),

  ('src', f'''  -- every source row, one shape; collapse rows that repeat the same event under several ids
    WITH s AS (
      SELECT source, source_id, upper(trim(symbol)) AS symbol, event_type,
        CASE WHEN event_type IN {SPLIT_T} THEN 'split' WHEN event_type IN {CASH_T} THEN 'cash' ELSE event_type END AS family,
        ex_date, share_ratio, cash_amount, currency, flags, other_symbol, other_ratio, terminal_cash, known_at,
        process_date, payload,
        -- a Yahoo "split" that is a price-adjustment factor (spin-off, foreign stock dividend): events.clean_split_ratio
        source = 'yfinance' AND coalesce(flags, '') LIKE '%yahoo_price_factor%' AS nonshare,
        -- Alpaca lists one payment twice under two ids with different labels (special and ordinary, or
        -- return of capital and ordinary): cash rows collapse across types, keeping the most specific label.
        CASE WHEN event_type IN {CASH_T} THEN 'cash' ELSE event_type END AS dedup_type,
        CASE event_type WHEN 'special_dividend' THEN 3 WHEN 'return_of_capital' THEN 2 WHEN 'capital_gain' THEN 1
                        ELSE 0 END AS label_rank
      FROM (SELECT * FROM {{ea}} UNION ALL BY NAME SELECT * FROM {{ey}})
      WHERE symbol IS NOT NULL AND trim(symbol) <> '' AND ex_date IS NOT NULL
        AND NOT (event_type IN {CASH_T} AND coalesce(flags, '') LIKE '%split_adjusted%'))
    SELECT source, symbol, arg_max(event_type, label_rank) AS event_type, family, ex_date, share_ratio, cash_amount,
      other_symbol, min(source_id) AS first_id, string_agg(source_id, ',' ORDER BY source_id) AS ids, count(*) AS dup_n,
      arg_min(currency, source_id) AS currency,
      nullif(array_to_string(list_sort(list_distinct(flatten(list(string_split(coalesce(flags, ''), ','))))
                                       .list_filter(lambda x: x <> '')), ','), '') AS flags,
      arg_min(other_ratio, source_id) AS other_ratio, arg_min(terminal_cash, source_id) AS terminal_cash,
      min(known_at) AS known_at, min(process_date) AS process_date, bool_or(nonshare) AS nonshare,
      CASE family WHEN 'split' THEN share_ratio WHEN 'cash' THEN cash_amount
           ELSE coalesce(any_value(other_ratio), any_value(terminal_cash)) END AS v
    FROM s GROUP BY source, symbol, dedup_type, family, ex_date, share_ratio, cash_amount, other_symbol'''),

  ('merged', '''  -- one row per economic event: Alpaca first, Yahoo fills what Alpaca lacks
    WITH a AS (SELECT * FROM src WHERE source = 'alpaca'), y AS (SELECT * FROM src WHERE source = 'yfinance'),
    pairs0 AS (
      SELECT a.first_id AS a_id, y.first_id AS y_id, y.ids AS y_ids, y.v AS y_v, y.nonshare AS y_nonshare,
        abs(a.ex_date - y.ex_date) AS dd, a.v / nullif(y.v, 0) AS r,
        coalesce(abs(a.v / nullif(y.v, 0) - 1) <= 0.02
                   OR (a.family = 'cash' AND abs(a.v - y.v) <= {YAHOO_CASH_ROUNDING} + 1e-9),
                 a.v IS NULL AND y.v IS NULL) AS within_2pct,
        -- ADRs: Alpaca's foreign dividends are NET of withholding (TSM 0.41 x 0.79 = 0.3239), Yahoo's are GROSS.
        -- Alpaca stays the applied amount, so total-return factors for ADRs use the net amount.
        coalesce(a.family = 'cash' AND a.flags LIKE '%foreign%' AND a.v / nullif(y.v, 0) BETWEEN 0.55 AND 1.0,
                 false) AS net_of_tax
      FROM a JOIN y ON y.symbol = a.symbol AND y.family = a.family AND abs(a.ex_date - y.ex_date) <= 3),
    -- a Yahoo price factor pairs with an Alpaca split-type row only when it agrees (never as the alt ratio)
    pairs AS (SELECT *, within_2pct OR net_of_tax AS agree FROM pairs0 WHERE within_2pct OR NOT y_nonshare),
    best AS (SELECT * FROM pairs QUALIFY row_number() OVER (PARTITION BY a_id ORDER BY agree DESC, dd, y_id) = 1),
    -- a Yahoo price factor next to an Alpaca spin-off / stock dividend (+-5 days) corroborates that event
    corro AS (
      SELECT y.first_id AS y_id, y.ids AS y_ids, y.v AS y_v, a.first_id AS a_id
      FROM y JOIN a ON a.symbol = y.symbol AND a.event_type IN ('spin_off', 'stock_dividend')
        AND abs(a.ex_date - y.ex_date) <= 5
      WHERE y.nonshare AND y.first_id NOT IN (SELECT y_id FROM pairs)
      QUALIFY row_number() OVER (PARTITION BY y.first_id
                                 ORDER BY abs(a.ex_date - y.ex_date), a.event_type = 'spin_off' DESC, a.first_id) = 1),
    corro_a AS (SELECT a_id, string_agg(y_ids, ',' ORDER BY y_ids) AS y_ids, max(y_v) AS y_v FROM corro GROUP BY 1)
    SELECT a.*, CASE WHEN b.agree OR c.a_id IS NOT NULL THEN 'alpaca,yfinance' ELSE 'alpaca' END AS sources,
      concat_ws(',', a.ids, CASE WHEN b.agree THEN b.y_ids END, c.y_ids) AS source_ids,
      CASE WHEN NOT b.agree THEN b.y_v END AS alt_value, CASE WHEN NOT b.agree THEN b.y_ids END AS alt_ids,
      CASE WHEN b.agree AND b.net_of_tax AND NOT b.within_2pct THEN b.y_v END AS yahoo_gross,
      CASE WHEN b.agree AND b.net_of_tax AND NOT b.within_2pct THEN round(1 - b.r, 4) END AS withholding,
      c.y_v AS yahoo_factor
    FROM a LEFT JOIN best b ON b.a_id = a.first_id LEFT JOIN corro_a c ON c.a_id = a.first_id
    UNION ALL BY NAME
    SELECT y.*, 'yfinance' AS sources, y.ids AS source_ids, NULL::DOUBLE AS alt_value, NULL AS alt_ids
    FROM y WHERE y.first_id NOT IN (SELECT y_id FROM pairs) AND y.first_id NOT IN (SELECT y_id FROM corro)
    UNION ALL BY NAME  -- override adds
    SELECT 'override' AS source, upper(symbol) AS symbol, event_type,
      CASE WHEN event_type IN {SPLIT_T} THEN 'split' WHEN event_type IN {CASH_T} THEN 'cash' ELSE event_type END AS family,
      ex_date, share_ratio, cash_amount, other_symbol, other_ratio, terminal_cash,
      'override:' || upper(symbol) || ':' || event_type || ':' || ex_date AS first_id,
      'override:' || upper(symbol) || ':' || event_type || ':' || ex_date AS ids, 1 AS dup_n,
      'override' AS sources, 'override:' || upper(symbol) || ':' || event_type || ':' || ex_date AS source_ids,
      loaded_at AS known_at, CASE WHEN event_type IN {SPLIT_T} THEN share_ratio ELSE cash_amount END AS v
    FROM {ov} WHERE op = 'add' '''.replace('{SPLIT_T}', SPLIT_T).replace('{CASH_T}', CASH_T)
                                 .replace('{YAHOO_CASH_ROUNDING}', str(YAHOO_CASH_ROUNDING))),

  ('ev', '''  -- set / suppress overrides applied to source events (inferred events get theirs in step `inferred`)
    WITH m AS (
      SELECT e.first_id, o.op, o.share_ratio, o.cash_amount, o.other_symbol, o.other_ratio, o.terminal_cash, o.note
      FROM merged e JOIN {ov} o ON o.op IN ('set', 'suppress') AND upper(o.symbol) = e.symbol
        AND o.event_type = e.event_type AND abs(o.ex_date - e.ex_date) <= 3
      QUALIFY row_number() OVER (PARTITION BY e.first_id ORDER BY o.op = 'suppress' DESC, abs(o.ex_date - e.ex_date)) = 1)
    SELECT e.* REPLACE (
        CASE WHEN m.op = 'set' THEN coalesce(m.share_ratio, e.share_ratio) ELSE e.share_ratio END AS share_ratio,
        CASE WHEN m.op = 'set' THEN coalesce(m.cash_amount, e.cash_amount) ELSE e.cash_amount END AS cash_amount,
        CASE WHEN m.op = 'set' THEN coalesce(m.other_symbol, e.other_symbol) ELSE e.other_symbol END AS other_symbol,
        CASE WHEN m.op = 'set' THEN coalesce(m.other_ratio, e.other_ratio) ELSE e.other_ratio END AS other_ratio,
        CASE WHEN m.op = 'set' THEN coalesce(m.terminal_cash, e.terminal_cash) ELSE e.terminal_cash END AS terminal_cash),
      CASE WHEN e.source = 'override' THEN 'add' ELSE m.op END AS override_op, m.note AS override_note
    FROM merged e LEFT JOIN m USING (first_id)'''),

  ('split_check', '''  -- split-type events against the raw price jumps within 14 days
    WITH e AS (SELECT * FROM ev WHERE family = 'split' AND share_ratio > 0),
    w AS (
      SELECT e.first_id, p.trade_date, p.close / p.prev_close AS k, p.trade_date < e.ex_date AS before
      FROM e JOIN px p ON p.symbol = e.symbol AND p.trade_date BETWEEN e.ex_date - 14 AND e.ex_date + 14),
    side AS (SELECT first_id, count(*) FILTER (WHERE before) AS n_before, count(*) FILTER (WHERE NOT before) AS n_after
             FROM w GROUP BY 1),
    hit AS (  -- closest jump whose size matches the source ratio
      SELECT w.first_id, w.trade_date, w.k FROM w JOIN e USING (first_id)
      WHERE abs(w.k * e.share_ratio - 1) <= 0.25
      QUALIFY row_number() OVER (PARTITION BY w.first_id ORDER BY abs(w.trade_date - e.ex_date), abs(lnp(w.k * e.share_ratio))) = 1),
    alt AS (  -- ... or Yahoo's disagreeing ratio
      SELECT w.first_id, w.trade_date, w.k FROM w JOIN e USING (first_id)
      WHERE e.alt_value > 0 AND abs(w.k * e.alt_value - 1) <= 0.25
      QUALIFY row_number() OVER (PARTITION BY w.first_id ORDER BY abs(w.trade_date - e.ex_date)) = 1),
    big AS (  -- biggest move in the expected direction (up for a reverse split), at least 30%
      SELECT w.first_id, arg_max(w.k, abs(lnp(w.k))) AS k, arg_max(w.trade_date, abs(lnp(w.k))) AS trade_date
      FROM w JOIN e USING (first_id)
      WHERE abs(lnp(w.k)) >= ln(1.3) AND sign(lnp(w.k)) = -sign(ln(e.share_ratio))
      GROUP BY 1),
    c AS (
      SELECT e.*, coalesce(s.n_before, 0) AS n_before, coalesce(s.n_after, 0) AS n_after,
        h.trade_date AS hit_date, h.k AS hit_k, a.trade_date AS alt_date, a.k AS alt_k, b.trade_date AS big_date, b.k AS big_k,
        CASE WHEN e.override_op IN ('add', 'set') THEN 'override'
             WHEN coalesce(e.nonshare, false) THEN 'yahoo_nonshare_factor'  -- Yahoo-only price factor: never a split
             WHEN abs(ln(e.share_ratio)) < ln(1.3) THEN 'small'
             WHEN h.k IS NOT NULL THEN 'match'
             WHEN coalesce(s.n_before, 0) = 0 OR coalesce(s.n_after, 0) = 0 THEN 'no_prices'
             WHEN b.k IS NULL THEN 'no_move'
             WHEN a.k IS NOT NULL THEN 'alt_match'
             ELSE 'mismatch' END AS outcome
      FROM e LEFT JOIN side s USING (first_id) LEFT JOIN hit h USING (first_id)
      LEFT JOIN alt a USING (first_id) LEFT JOIN big b USING (first_id))
    SELECT c.* REPLACE (
        CASE WHEN outcome = 'alt_match' THEN alt_value ELSE share_ratio END AS share_ratio,
        CASE WHEN outcome IN ('match', 'override') AND hit_date IS NOT NULL THEN hit_date
             WHEN outcome = 'alt_match' THEN alt_date
             WHEN outcome = 'mismatch' AND abs(big_date - c.ex_date) <= 7 THEN big_date ELSE c.ex_date END AS ex_date),
      c.ex_date AS ex_date_recorded,
      CASE WHEN outcome IN ('match', 'override') THEN hit_k WHEN outcome = 'alt_match' THEN alt_k
           WHEN outcome = 'mismatch' THEN big_k END AS observed_jump,
      CASE outcome WHEN 'override' THEN 'override' WHEN 'match' THEN 'confirmed' WHEN 'small' THEN 'source_only'
                   WHEN 'no_prices' THEN 'source_only' WHEN 'no_move' THEN 'no_move' ELSE 'conflict' END AS confidence,
      CASE WHEN outcome IN ('no_move', 'yahoo_nonshare_factor') THEN 'flagged' ELSE 'applied' END AS status
    FROM c'''),

  ('news_hits', f'''  -- headlines that disqualify or corroborate an inferred split, per symbol and ET date
    SELECT trim(s) AS symbol, d, bool_or(regexp_matches(headline, '({DISQUALIFY_NEWS})', 'i')) AS bad,
      bool_or(regexp_matches(headline, '({DEAL_NEWS})', 'i')) AS deal,
      bool_or(regexp_matches(headline, '({SPLIT_NEWS})', 'i')) AS split_word
    FROM (SELECT (created_at AT TIME ZONE 'America/New_York')::DATE AS d, headline,
                 unnest(string_split(symbols, ',')) AS s
          FROM {{news}} WHERE regexp_matches(headline, '({DISQUALIFY_NEWS}|{DEAL_NEWS}|{SPLIT_NEWS})', 'i'))
    GROUP BY 1, 2'''),

  ('adj_roots', r'''  -- adjusted option roots (symbol root + one digit) and the first day each was seen
    WITH r AS (
      SELECT underlying AS root, min(trade_date) AS first_date FROM {option_bars}
      WHERE regexp_matches(underlying, '^[A-Z]+[0-9]$') GROUP BY 1
      UNION ALL
      SELECT regexp_extract(contract, '^([A-Z]+[0-9])[0-9]{6}[CP][0-9]{8}$', 1),
        min(coalesce(open_interest_date, observed_at::DATE))
      FROM {oco} WHERE regexp_matches(contract, '^[A-Z]+[0-9][0-9]{6}[CP][0-9]{8}$') GROUP BY 1),
    g AS (SELECT min(trade_date) AS start FROM {option_bars})
    SELECT left(root, length(root) - 1) AS base, root, min(first_date) AS first_date FROM r, g
    GROUP BY 1, 2
    HAVING min(first_date) > coalesce(any_value(g.start), DATE '1900-01-01') + 5  -- roots already there when coverage began'''),

  ('cusip_changes', '''  -- a new CUSIP for a symbol (any Alpaca action carrying old and new CUSIPs)
    SELECT DISTINCT s AS symbol, d FROM (
      SELECT unnest([symbol, other_symbol]) AS s, coalesce(ex_date, process_date) AS d,
        nullif(payload::JSON->>'new_cusip', '') AS new_c,
        coalesce(nullif(payload::JSON->>'old_cusip', ''), nullif(payload::JSON->>'cusip', '')) AS old_c
      FROM {ea} WHERE payload LIKE '%new_cusip%')
    WHERE s IS NOT NULL AND new_c IS NOT NULL AND old_c IS NOT NULL AND new_c <> old_c'''),

  ('inferred', f'''  -- unrecorded splits: price gate, then disqualifiers and outside-price corroboration
    WITH j AS (
      SELECT symbol, trade_date, n, open, close, prev_close, volume, close / prev_close AS k, open / prev_close AS ko
      FROM px WHERE prev_close > 0 AND (close / prev_close >= 1.35 OR close / prev_close <= 0.74)),
    c0 AS (
      SELECT j.*, CASE WHEN j.k < 1 THEN s.r ELSE 1.0 / s.r END AS ratio
      FROM j, (SELECT unnest({INFER_RATIOS})::DOUBLE AS r) s),
    c AS (
      SELECT *, ln(k * ratio) AS residual FROM c0
      WHERE abs(ln(k * ratio)) < 0.05 AND abs(lnp(ko * ratio)) < 0.15
        AND NOT EXISTS (SELECT 1 FROM split_check e WHERE e.symbol = c0.symbol
                        AND least(abs(e.ex_date - c0.trade_date), abs(e.ex_date_recorded - c0.trade_date)) <= 10)
        AND NOT EXISTS (SELECT 1 FROM ev e WHERE e.symbol = c0.symbol AND e.family = 'spin_off'
                        AND abs(e.ex_date - c0.trade_date) <= 10)
      QUALIFY row_number() OVER (PARTITION BY symbol, trade_date ORDER BY abs(ln(k * ratio))) = 1),
    stats AS (
      SELECT c.symbol, c.trade_date,
        median(p.close) FILTER (WHERE p.n BETWEEN c.n + 1 AND c.n + 5) AS med_after,
        median(p.close) FILTER (WHERE p.n BETWEEN c.n - 5 AND c.n - 1) AS med_before,
        count(*) FILTER (WHERE p.n BETWEEN c.n + 1 AND c.n + 5) AS n_after,
        count(*) FILTER (WHERE p.n BETWEEN c.n - 5 AND c.n - 1) AS n_before,
        median(p.volume) FILTER (WHERE p.n BETWEEN c.n - 20 AND c.n - 1) AS vol_med20,
        median(p.volume) FILTER (WHERE p.n BETWEEN c.n + 1 AND c.n + 10) AS vol_after10,
        median(p.volume) FILTER (WHERE p.n BETWEEN c.n - 10 AND c.n - 1) AS vol_before10
      FROM c JOIN px p ON p.symbol = c.symbol AND p.n BETWEEN c.n - 20 AND c.n + 10 AND p.n <> c.n
      GROUP BY 1, 2),
    g AS (  -- price gate: both levels held 5 sessions (at least 3 bars each side)
      SELECT c.*, s.* EXCLUDE (symbol, trade_date)
      FROM c JOIN stats s USING (symbol, trade_date)
      WHERE s.n_after >= 3 AND s.n_before >= 3
        AND abs(ln(s.med_after / c.close)) < least(0.5 * abs(ln(c.k)), ln(1.6))
        AND abs(ln(s.med_before / c.prev_close)) < least(0.5 * abs(ln(c.k)), ln(1.6))),
    f AS (
      SELECT g.*,
        EXISTS (SELECT 1 FROM {{earnings}} e WHERE e.symbol = g.symbol
                AND abs(e.expected_earnings_date - g.trade_date) <= 1) AS dq_earnings,
        EXISTS (SELECT 1 FROM news_hits h WHERE h.symbol = g.symbol AND abs(h.d - g.trade_date) <= 2
                AND (h.bad OR (h.deal AND g.ratio < 1))) AS dq_news,
        -- forward candidates only: on a real reverse split the x ratio normalization inflates ex-day volume
        g.ratio > 1 AND coalesce(g.volume / g.ratio > 5 * g.vol_med20, false) AS dq_volume_spike,
        coalesce(g.vol_after10 / nullif(g.vol_before10, 0) / g.ratio BETWEEN 0.5 AND 1.5, false) AS co_volume,
        EXISTS (SELECT 1 FROM adj_roots r WHERE r.base = replace(g.symbol, '.', '')
                AND abs(r.first_date - g.trade_date) <= 5) AS co_option_root,
        EXISTS (SELECT 1 FROM news_hits h WHERE h.symbol = g.symbol AND h.split_word AND abs(h.d - g.trade_date) <= 10) AS co_news,
        EXISTS (SELECT 1 FROM cusip_changes x WHERE x.symbol = g.symbol AND abs(x.d - g.trade_date) <= 10) AS co_cusip
      FROM g),
    h AS (
      SELECT *, dq_earnings OR dq_news OR dq_volume_spike AS disqualified,
        co_volume::INT + co_option_root::INT + co_news::INT + co_cusip::INT AS corroborations,
        greatest(ratio, 1 / ratio) >= 5 AS big
      FROM f
      -- a 1.5-4x move with nothing outside price pointing at a split is just a price move, not a candidate
      WHERE greatest(ratio, 1 / ratio) >= 5
         OR co_volume::INT + co_option_root::INT + co_news::INT + co_cusip::INT >= 1)
    SELECT 'inferred' AS source, symbol, CASE WHEN ratio > 1 THEN 'split' ELSE 'reverse_split' END AS event_type,
      'split' AS family, trade_date AS ex_date, NULL::DATE AS ex_date_recorded, ratio AS share_ratio,
      'inferred:' || symbol || ':' || trade_date AS first_id, 'inferred:' || symbol || ':' || trade_date AS source_ids,
      'inferred' AS sources, k AS observed_jump, prev_close,
      CASE WHEN NOT disqualified AND corroborations >= CASE WHEN big THEN 1 ELSE 2 END THEN 'inferred_high'
           ELSE 'inferred_low' END AS confidence,
      json_object(
        'residual', round(residual, 4), 'open_gap', round(ko, 4), 'held_after', round(med_after / close, 3),
        'held_before', round(med_before / prev_close, 3),
        'volume_ratio', round(vol_after10 / nullif(vol_before10, 0), 3),
        'corroborations', list_filter([CASE WHEN co_volume THEN 'volume_scaling' END,
          CASE WHEN co_option_root THEN 'adjusted_option_root' END, CASE WHEN co_news THEN 'split_news' END,
          CASE WHEN co_cusip THEN 'cusip_change' END], lambda x: x IS NOT NULL),
        'disqualifiers', list_filter([CASE WHEN dq_earnings THEN 'earnings' END, CASE WHEN dq_news THEN 'news' END,
          CASE WHEN dq_volume_spike THEN 'volume_spike' END], lambda x: x IS NOT NULL),
        'required', CASE WHEN big THEN 1 ELSE 2 END)::VARCHAR AS evidence
    FROM h'''),

  ('inferred_ov', '''  -- set / suppress overrides on inferred events
    WITH m AS (
      SELECT i.first_id, o.op, o.share_ratio, o.note
      FROM inferred i JOIN {ov} o ON o.op IN ('set', 'suppress') AND upper(o.symbol) = i.symbol
        AND o.event_type = i.event_type AND abs(o.ex_date - i.ex_date) <= 3
      QUALIFY row_number() OVER (PARTITION BY i.first_id ORDER BY o.op = 'suppress' DESC, abs(o.ex_date - i.ex_date)) = 1)
    SELECT i.* REPLACE (CASE WHEN m.op = 'set' THEN coalesce(m.share_ratio, i.share_ratio) ELSE i.share_ratio END AS share_ratio,
                        CASE WHEN m.op = 'set' THEN 'override' ELSE i.confidence END AS confidence),
      m.op AS override_op, m.note AS override_note
    FROM inferred i LEFT JOIN m USING (first_id)'''),

  ('cash_check', f'''  -- cash events priced against the last raw close before ex_date
    WITH e AS (
      SELECT e.*, p.close AS prev_close FROM (SELECT * FROM ev WHERE family = 'cash') e
      ASOF LEFT JOIN px p ON p.symbol = e.symbol AND e.ex_date > p.trade_date)
    SELECT *,
      CASE WHEN override_op IN ('add', 'set') THEN NULL
           WHEN prev_close IS NULL THEN NULL
           WHEN cash_amount >= prev_close THEN 'ge_price'
           WHEN cash_amount > 1000 THEN 'over_1000'
           WHEN cash_amount > 0.5 * prev_close AND event_type NOT IN ('special_dividend', 'return_of_capital') THEN 'over_half'
           WHEN currency IS NOT NULL AND currency <> 'USD' THEN 'currency' END AS problem,
      CASE WHEN cash_amount > 0 AND cash_amount < prev_close THEN 1 - cash_amount / prev_close END AS factor
    FROM e'''),

  ('spin_check', '''  -- spin-offs priced from the spun-off company's first close (within 10 days)
    WITH e AS (
      SELECT e.*, pc.close AS prev_close, s.close AS spin_close, s.trade_date AS spin_date
      FROM (SELECT * FROM ev WHERE family = 'spin_off') e
      ASOF LEFT JOIN px pc ON pc.symbol = e.symbol AND e.ex_date > pc.trade_date
      ASOF LEFT JOIN px s ON s.symbol = e.other_symbol AND e.ex_date <= s.trade_date)
    SELECT *, CASE WHEN spin_date - ex_date <= 10 AND other_ratio > 0 AND prev_close > 0
                   THEN 1 - other_ratio * spin_close / prev_close END AS factor
    FROM e'''),

  ('ce0', f'''  -- resolved events, plus helper columns (family, process_date, issue inputs)
    WITH s AS (
      SELECT symbol, event_type, family, ex_date, ex_date_recorded, share_ratio, NULL::DOUBLE AS cash_amount, currency,
        flags, other_symbol, other_ratio, terminal_cash, 'split' AS factor_kind, 1 / share_ratio AS price_factor,
        NULL::DOUBLE AS prev_close, 1 / share_ratio AS expected_jump, observed_jump, confidence,
        CASE WHEN override_op = 'suppress' THEN 'suppressed' ELSE status END AS status,
        sources, source_ids, first_id, known_at, process_date, alt_value, alt_ids, override_op, outcome AS check_result,
        json_object('outcome', outcome, 'bars_before', n_before, 'bars_after', n_after,
          'biggest_move', round(big_k, 4), 'biggest_move_date', big_date, 'yahoo_ratio', alt_value,
          'yahoo_price_factor', yahoo_factor, 'duplicate_ids', dup_n, 'override_note', override_note,
          'self_merger_cash', CASE WHEN coalesce(flags, '') LIKE '%self_merger_cash%' THEN split_check.cash_amount END
          )::VARCHAR AS evidence
      FROM split_check
      UNION ALL BY NAME
      SELECT symbol, event_type, family, ex_date, NULL AS ex_date_recorded, share_ratio, 'split' AS factor_kind,
        1 / share_ratio AS price_factor, prev_close, 1 / share_ratio AS expected_jump, observed_jump, confidence,
        CASE WHEN override_op = 'suppress' THEN 'suppressed'
             WHEN confidence IN ('inferred_high', 'override') THEN 'applied' ELSE 'flagged' END AS status,
        sources, source_ids, first_id, now() AS known_at, override_op, 'inferred' AS check_result, evidence
      FROM inferred_ov
      UNION ALL BY NAME
      SELECT symbol, event_type, family, ex_date, NULL AS share_ratio, cash_amount, currency, flags, other_symbol,
        other_ratio, terminal_cash, 'dividend' AS factor_kind, factor AS price_factor, prev_close,
        CASE WHEN override_op IN ('add', 'set') THEN 'override' WHEN problem IS NOT NULL THEN 'outlier'
             WHEN alt_value IS NOT NULL THEN 'conflict' WHEN sources LIKE '%,%' THEN 'confirmed' ELSE 'source_only' END AS confidence,
        CASE WHEN override_op = 'suppress' THEN 'suppressed' WHEN problem IS NOT NULL THEN 'flagged' ELSE 'applied' END AS status,
        sources, source_ids, first_id, known_at, process_date, alt_value, alt_ids, override_op, problem AS check_result,
        json_object('problem', problem, 'cash_over_price', round(cash_amount / prev_close, 4), 'yahoo_amount', alt_value,
          'yahoo_gross', yahoo_gross, 'withholding_rate', withholding,
          'duplicate_ids', dup_n, 'override_note', override_note)::VARCHAR AS evidence
      FROM cash_check
      UNION ALL BY NAME
      SELECT symbol, event_type, family, ex_date, share_ratio, cash_amount, currency, flags, other_symbol, other_ratio,
        terminal_cash, 'distribution' AS factor_kind, factor AS price_factor, prev_close,
        CASE WHEN override_op IN ('add', 'set') THEN 'override' WHEN factor > 0.05 AND factor < 0.999 THEN 'source_only'
             ELSE 'inferred_low' END AS confidence,
        CASE WHEN override_op = 'suppress' THEN 'suppressed'
             WHEN factor > 0.05 AND factor < 0.999 THEN 'applied' ELSE 'flagged' END AS status,
        sources, source_ids, first_id, known_at, process_date, override_op,
        CASE WHEN factor > 0.05 AND factor < 0.999 THEN 'priced' ELSE 'unpriced' END AS check_result,
        json_object('spin_close', spin_close, 'spin_date', spin_date, 'parent_prev_close', prev_close,
          'yahoo_price_factor', yahoo_factor, 'override_note', override_note)::VARCHAR AS evidence
      FROM spin_check
      UNION ALL BY NAME  -- everything else: no price factor (terminal events feed delisting_returns)
      SELECT symbol, event_type, family, ex_date, share_ratio, cash_amount, currency, flags, other_symbol, other_ratio,
        terminal_cash, NULL AS factor_kind, NULL::DOUBLE AS price_factor,
        CASE WHEN override_op IN ('add', 'set') THEN 'override' ELSE 'source_only' END AS confidence,
        CASE WHEN override_op = 'suppress' THEN 'suppressed' WHEN event_type = 'rights' THEN 'flagged'
             ELSE 'applied' END AS status,
        sources, source_ids, first_id, known_at, process_date, override_op,
        json_object('duplicate_ids', dup_n, 'override_note', override_note)::VARCHAR AS evidence
      FROM ev WHERE family NOT IN ('split', 'cash', 'spin_off'))
    SELECT md5(concat_ws('|', symbol, event_type, coalesce(ex_date_recorded, ex_date)::VARCHAR, first_id)) AS event_id,
      *, now() AS derived_at
    FROM s'''),

  ('worse', '''  -- applied events (not overrides) that leave the ex-day adjusted move > 45% and bigger than raw
    WITH b AS (
      SELECT c.event_id, c.symbol, c.family, c.override_op, c.price_factor, p.trade_date AS bar_date,
        p.close / p.prev_close AS k
      FROM (SELECT * FROM ce0 WHERE status = 'applied' AND price_factor > 0) c
      ASOF LEFT JOIN px p ON p.symbol = c.symbol AND p.trade_date >= c.ex_date),
    d AS (SELECT symbol, bar_date, any_value(k) AS k, exp(sum(ln(price_factor))) AS f FROM b
          WHERE bar_date IS NOT NULL GROUP BY 1, 2)
    SELECT b.event_id, d.bar_date, d.k, d.k / d.f - 1 AS adj_ret,
      CASE WHEN b.family = 'split' THEN 'split_makes_worse' ELSE 'factor_makes_worse' END AS outcome
    FROM b JOIN d USING (symbol, bar_date)
    WHERE coalesce(b.override_op, '') NOT IN ('add', 'set')
      AND (b.family = 'split' OR abs(ln(b.price_factor)) >= ln(1.25))  -- 1 - 1/1.25 = 20% of the price
      AND abs(d.k / d.f - 1) > 0.45 AND abs(d.k / d.f - 1) > abs(d.k - 1)'''),

  ('ce_full', '''  -- ce0 with the events in `worse` demoted to flagged (check_result = worse.outcome)
    SELECT c.* REPLACE (
        CASE WHEN w.event_id IS NULL THEN c.confidence ELSE 'conflict' END AS confidence,
        CASE WHEN w.event_id IS NULL THEN c.status ELSE 'flagged' END AS status,
        CASE WHEN w.event_id IS NULL THEN c.check_result ELSE w.outcome END AS check_result,
        CASE WHEN w.event_id IS NULL THEN c.evidence
             ELSE json_merge_patch(c.evidence, json_object('demoted', w.outcome, 'bar_date', w.bar_date,
                    'raw_return', round(w.k - 1, 4), 'adjusted_return', round(w.adj_ret, 4)))::VARCHAR END AS evidence),
      w.k AS worse_k
    FROM ce0 c LEFT JOIN worse w USING (event_id)'''),
]

CORPORATE_EVENTS = '''
SELECT event_id, symbol, event_type, ex_date, ex_date_recorded, share_ratio, cash_amount, currency, flags,
  other_symbol, other_ratio, terminal_cash, factor_kind, price_factor, prev_close, expected_jump, observed_jump,
  confidence, status, sources, source_ids, evidence, known_at, derived_at
FROM ce_full'''

# Applied split-type events, collapsed per (symbol, ex_date); same columns as before the resolution pass.
SPLIT_HISTORY = '''
WITH s AS (
  SELECT *, split_part(source_ids, ',', 1) AS first_src FROM ce_full
  WHERE family = 'split' AND status = 'applied' AND share_ratio > 0),
g AS (
  SELECT symbol, ex_date, min(ex_date_recorded) AS ex_date_recorded, exp(sum(ln(share_ratio))) AS ratio,
    bool_and(event_type = 'stock_dividend') AS all_stock_div,
    CASE WHEN bool_or(confidence = 'override') THEN 'override' WHEN bool_or(sources LIKE '%alpaca%') THEN 'alpaca'
         WHEN bool_or(sources = 'inferred') THEN 'inferred' ELSE 'yfinance' END AS source,
    max(observed_jump) AS observed_jump, min(process_date) AS process_date,
    min(first_src) FILTER (WHERE sources LIKE 'alpaca%') AS action_id
  FROM s GROUP BY symbol, ex_date)
SELECT symbol, ex_date, ex_date_recorded,
  CASE WHEN all_stock_div THEN 'stock_dividends' WHEN ratio >= 1 THEN 'forward_splits' ELSE 'reverse_splits' END AS action_type,
  CASE WHEN ratio >= 1 THEN 1 ELSE 1 / ratio END AS old_rate, CASE WHEN ratio >= 1 THEN ratio ELSE 1 END AS new_rate,
  ratio, source, observed_jump, process_date, action_id, now() AS derived_at
FROM g'''

# ---------------------------------------------------------------- data issues
# Inputs for the issue checks (TEMP tables), then ISSUES_SQL builds the current issue set.
ISSUE_STEPS = [
  ('ev_bar', '''  -- every resolved event mapped to the first bar on/after its ex_date (session index n)
    SELECT c.event_id, c.symbol, c.event_type, c.family, c.ex_date, c.status, c.factor_kind, c.price_factor,
      c.confidence, p.trade_date AS bar_date, p.n
    FROM (SELECT * FROM ce_full WHERE status <> 'suppressed') c
    ASOF LEFT JOIN px p ON p.symbol = c.symbol AND p.trade_date >= c.ex_date'''),

  ('adj_ret', '''  -- daily return after all applied factors (= prices_adjusted.return_tr): k / factor of that bar's events
    WITH ef AS (
      SELECT symbol, bar_date, exp(sum(ln(price_factor))) AS f, bool_or(confidence = 'override') AS has_override
      FROM ev_bar WHERE status = 'applied' AND price_factor > 0 AND bar_date IS NOT NULL GROUP BY 1, 2)
    SELECT p.symbol, p.trade_date, p.n, p.prev_close, p.close / p.prev_close AS k, coalesce(ef.f, 1) AS f,
      coalesce(ef.has_override, false) AS has_override,
      p.close / (p.prev_close * coalesce(ef.f, 1)) - 1 AS ret, ef.f IS NOT NULL AS event_day
    FROM px p LEFT JOIN ef ON ef.symbol = p.symbol AND ef.bar_date = p.trade_date
    WHERE p.prev_close > 0 AND (ef.f IS NOT NULL OR abs(p.close / p.prev_close - 1) > 0.45)'''),
]

ISSUES_SQL = f'''
WITH ce AS (SELECT * FROM ce_full WHERE status <> 'suppressed'),
px_span AS (SELECT symbol, min(trade_date) AS first_bar, max(trade_date) AS last_bar FROM px GROUP BY 1),
adr AS (SELECT DISTINCT upper(trim(symbol)) AS symbol FROM {{ea}}
        WHERE event_type IN {CASH_T} AND coalesce(flags, '') LIKE '%foreign%'),
wr AS (SELECT DISTINCT symbol FROM {{securities}} WHERE regexp_matches(lower(name), {WARRANT_RIGHT_NAME})),
i AS (
  -- splits
  SELECT 'split_no_move' AS issue_type, 'warn' AS severity, symbol, ex_date AS event_date, 'corporate_events' AS table_name,
    json_object('event_id', event_id, 'event_type', event_type, 'share_ratio', share_ratio, 'sources', sources, 'evidence', evidence::JSON)::VARCHAR AS details,
    ov_line(symbol, ex_date_recorded, event_type, 'suppress', NULL, NULL, 'no price move within 14 days; spin-off or mislabel?') AS suggested_override
  FROM ce WHERE family = 'split' AND confidence = 'no_move'
  UNION ALL
  SELECT 'split_ratio_mismatch', 'warn', symbol, ex_date, 'corporate_events',
    json_object('event_id', event_id, 'event_type', event_type, 'share_ratio', share_ratio, 'observed_jump', observed_jump,
                'implied_ratio', round(1 / observed_jump, 4), 'evidence', evidence::JSON)::VARCHAR,
    ov_line(symbol, ex_date_recorded, event_type, 'set', 1 / observed_jump, NULL, 'ratio from observed jump; verify')
  FROM ce WHERE family = 'split' AND check_result IN ('mismatch', 'alt_match')
  UNION ALL
  SELECT 'split_no_prices', 'info', symbol, ex_date, 'corporate_events',
    json_object('event_id', event_id, 'event_type', event_type, 'share_ratio', share_ratio,
                'hint', 'no bars on one side; scripts/seed_delisted_prices.py may fill them')::VARCHAR, NULL
  FROM ce WHERE family = 'split' AND check_result = 'no_prices'
    -- only inside the symbol's price history: a symbol with no bars, or a split before its first bar (prices
    -- start 2016, Yahoo's splits go back to 1962), is out of scope, not a gap
    AND EXISTS (SELECT 1 FROM px_span s WHERE s.symbol = ce.symbol AND ce.ex_date BETWEEN s.first_bar AND s.last_bar)
  UNION ALL
  SELECT 'yahoo_nonshare_factor', 'warn', symbol, ex_date, 'corporate_events',
    json_object('event_id', event_id, 'event_type', event_type, 'yahoo_factor', share_ratio, 'sources', sources,
                'hint', 'Yahoo price-adjustment factor (spin-off or foreign stock dividend?), not applied as a split; '
                        || 'no Alpaca spin-off or stock dividend within 5 days')::VARCHAR,
    ov_line(symbol, ex_date, event_type, 'suppress', NULL, NULL, 'Yahoo price factor, not a share split')
  FROM ce WHERE check_result = 'yahoo_nonshare_factor'
  UNION ALL
  SELECT 'self_merger_cash', 'info', symbol, ex_date, 'corporate_events',  -- recapitalization: the cash is not applied
    json_object('event_id', event_id, 'event_type', event_type, 'share_ratio', share_ratio,
                'cash_per_share', (evidence::JSON->>'self_merger_cash')::DOUBLE, 'sources', sources,
                'hint', 'Alpaca booked a share exchange plus cash as a merger into the same symbol; the share ratio '
                        || 'is applied, the cash is not')::VARCHAR,
    ov_line(symbol, coalesce(ex_date_recorded, ex_date), 'special_dividend', 'add', NULL,
            (evidence::JSON->>'self_merger_cash')::DOUBLE, 'cash paid with the share exchange; verify')
  FROM ce WHERE family = 'split' AND coalesce(flags, '') LIKE '%self_merger_cash%'
  UNION ALL
  SELECT 'split_makes_worse', 'warn', symbol, ex_date, 'corporate_events',
    json_object('event_id', event_id, 'event_type', event_type, 'share_ratio', share_ratio, 'sources', sources,
                'evidence', evidence::JSON)::VARCHAR,
    CASE WHEN abs(ln(worse_k)) >= ln(1.3)
         THEN ov_line(symbol, coalesce(ex_date_recorded, ex_date), event_type, 'set', 1 / worse_k, NULL,
                      'ratio from the ex-day jump; verify')
         ELSE ov_line(symbol, coalesce(ex_date_recorded, ex_date), event_type, 'suppress', NULL, NULL,
                      'no matching price move; verify') END
  FROM ce WHERE check_result = 'split_makes_worse'
  UNION ALL
  SELECT 'factor_makes_worse', 'warn', symbol, ex_date, 'corporate_events',
    json_object('event_id', event_id, 'event_type', event_type, 'cash_amount', cash_amount, 'other_symbol', other_symbol,
                'price_factor', price_factor, 'prev_close', prev_close, 'sources', sources,
                'evidence', evidence::JSON)::VARCHAR,
    ov_line(symbol, ex_date, event_type, 'suppress', NULL, NULL, 'no matching ex-day drop; verify the amount')
  FROM ce WHERE check_result = 'factor_makes_worse'
  UNION ALL
  SELECT 'source_conflict', 'warn', symbol, ex_date, 'corporate_events',
    json_object('event_id', event_id, 'event_type', event_type, 'value', coalesce(share_ratio, cash_amount),
                'yahoo_value', alt_value, 'yahoo_ids', alt_ids)::VARCHAR,
    ov_line(symbol, coalesce(ex_date_recorded, ex_date), event_type, 'set',
            CASE WHEN family = 'split' THEN share_ratio END, CASE WHEN family = 'cash' THEN cash_amount END, 'pick the right value')
  FROM ce WHERE alt_value IS NOT NULL
  UNION ALL
  SELECT CASE WHEN confidence = 'inferred_high' THEN 'inferred_high' ELSE 'inferred_low' END,
    CASE WHEN confidence = 'inferred_high' THEN 'info' ELSE 'warn' END, symbol, ex_date, 'corporate_events',
    json_object('event_id', event_id, 'share_ratio', share_ratio, 'observed_jump', observed_jump, 'evidence', evidence::JSON)::VARCHAR,
    CASE WHEN confidence = 'inferred_high'
         THEN ov_line(symbol, ex_date, event_type, 'suppress', NULL, NULL, 'not a split (real move)')
         ELSE ov_line(symbol, ex_date, event_type, 'add', share_ratio, NULL, 'confirmed split; verify') END
  FROM ce WHERE check_result = 'inferred' AND confidence IN ('inferred_high', 'inferred_low')
  UNION ALL
  -- cash
  SELECT 'dividend_ge_price', 'warn', symbol, ex_date, 'corporate_events',  -- flagged, never applied
    json_object('event_id', event_id, 'event_type', event_type, 'cash_amount', cash_amount, 'prev_close', prev_close)::VARCHAR,
    ov_line(symbol, ex_date, event_type, 'suppress', NULL, NULL, 'amount >= previous close')
  FROM ce WHERE family = 'cash' AND check_result = 'ge_price'
  UNION ALL
  SELECT 'dividend_outlier', 'warn', symbol, ex_date, 'corporate_events',
    json_object('event_id', event_id, 'event_type', event_type, 'cash_amount', cash_amount, 'prev_close', prev_close,
                'currency', currency, 'problem', check_result)::VARCHAR,
    ov_line(symbol, ex_date, event_type, 'set', NULL, cash_amount, 'confirm amount (or suppress)')
  FROM ce WHERE family = 'cash' AND check_result IN ('over_1000', 'over_half', 'currency')
  UNION ALL
  SELECT 'special_dividend_large', 'info', symbol, ex_date, 'corporate_events',
    json_object('event_id', event_id, 'cash_amount', cash_amount, 'prev_close', prev_close,
                'pct_of_price', round(cash_amount / prev_close, 4), 'occ_threshold', cash_amount >= 12.5)::VARCHAR, NULL
  FROM ce WHERE event_type = 'special_dividend' AND status = 'applied'
    AND (cash_amount >= 12.5 OR cash_amount > 0.1 * prev_close)
  UNION ALL
  -- spin-offs, terminal events
  SELECT 'spin_off_unpriced',
    CASE WHEN length(other_symbol) = 9 AND regexp_matches(other_symbol, '[0-9]') THEN 'info' ELSE 'warn' END,
    symbol, ex_date, 'corporate_events',
    json_object('event_id', event_id, 'other_symbol', other_symbol, 'other_ratio', other_ratio,
                'price_factor', price_factor, 'evidence', evidence::JSON)::VARCHAR,
    ov_line(symbol, ex_date, event_type, 'suppress', NULL, NULL, 'spin-off cannot be priced')
  FROM ce WHERE family = 'spin_off' AND check_result = 'unpriced'
  UNION ALL
  SELECT 'merger_no_terminal', 'warn', t.symbol, t.ex_date, 'corporate_events',
    json_object('event_id', t.event_id, 'event_type', t.event_type, 'other_symbol', t.other_symbol,
                'other_ratio', t.other_ratio, 'terminal_cash', t.terminal_cash, 'acquirer_priced', a.close IS NOT NULL)::VARCHAR, NULL
  FROM (SELECT * FROM ce WHERE event_type IN ('cash_merger', 'stock_merger', 'stock_cash_merger') AND status = 'applied') t
  ASOF LEFT JOIN px a ON a.symbol = t.other_symbol AND a.trade_date >= t.ex_date
  WHERE EXISTS (SELECT 1 FROM px p WHERE p.symbol = t.symbol)  -- only targets we hold prices for
    AND ((t.event_type IN ('cash_merger', 'stock_cash_merger') AND NOT coalesce(t.terminal_cash, 0) > 0)
     OR (t.event_type IN ('stock_merger', 'stock_cash_merger')
         AND (NOT coalesce(t.other_ratio, 0) > 0 OR a.close IS NULL OR a.trade_date - t.ex_date > 10)))
  UNION ALL
  SELECT CASE WHEN first_after - coalesce(last_before, ex_date) > 60 THEN 'ticker_reuse' ELSE 'prices_after_delisting' END,
    'warn', symbol, ex_date, 'prices',
    json_object('event_type', event_type, 'last_bar_before', last_before, 'first_bar_after', first_after,
                'bars_after', bars_after)::VARCHAR, NULL
  FROM (
    SELECT t.symbol, t.ex_date, t.event_type,
      max(p.trade_date) FILTER (WHERE p.trade_date <= t.ex_date) AS last_before,
      min(p.trade_date) FILTER (WHERE p.trade_date > t.ex_date + 5) AS first_after,
      count(*) FILTER (WHERE p.trade_date > t.ex_date + 5) AS bars_after
    FROM (SELECT * FROM ce WHERE event_type IN {TERM_T} AND status = 'applied'
          QUALIFY row_number() OVER (PARTITION BY symbol ORDER BY ex_date DESC) = 1) t
    JOIN px p ON p.symbol = t.symbol GROUP BY ALL)
  WHERE bars_after > 0
  UNION ALL
  -- factor sanity. Cumulative factor out of [1e-12, 1e12]: serial real reverse splits get there (WHLR: 19
  -- price-confirmed splits, ~5e12), and every source event was checked against prices on its own, so it is an
  -- error only when an override is part of the chain (a typo in the CSV), else warn.
  SELECT 'factor_sanity', CASE WHEN bool_or(is_ov) THEN 'error' ELSE 'warn' END, symbol, min(ex_date),
    'corporate_events',
    json_object('check', 'cumulative_factor', 'min_factor', min(cum), 'max_factor', max(cum),
                'override_in_chain', bool_or(is_ov))::VARCHAR, NULL
  FROM (SELECT symbol, ex_date, confidence = 'override' AS is_ov,
          {cum_factor('price_factor')} AS cum
        FROM ce WHERE status = 'applied' AND price_factor > 0)
  GROUP BY symbol HAVING min(cum) < 1e-12 OR max(cum) > 1e12
  UNION ALL
  -- An applied adjustment that makes its ex-day move worse. Step `worse` demoted the non-override events, so what
  -- is left is an override (error) or several small factors adding up, e.g. dividends mapped onto the first bar
  -- after a gap in prices (warn); below a 20% factor it is not material (unexplained_jump covers the day).
  SELECT 'factor_sanity', CASE WHEN r.has_override THEN 'error' ELSE 'warn' END, r.symbol, r.trade_date, 'prices_adjusted',
    json_object('check', 'adjustment_worse', 'raw_return', round(r.k - 1, 4), 'adjusted_return', round(r.ret, 4),
                'factor', r.f, 'events', (SELECT list(e.event_id) FROM ev_bar e WHERE e.symbol = r.symbol
                                           AND e.bar_date = r.trade_date AND e.status = 'applied'
                                           AND e.price_factor > 0))::VARCHAR,
    NULL
  FROM adj_ret r WHERE r.event_day AND abs(r.ret) > 0.45 AND abs(r.ret) > abs(r.k - 1) AND abs(ln(r.f)) >= ln(1.25)
  UNION ALL
  -- big moves no event explains (consecutive days grouped). On an ADR (Alpaca 'foreign' cash dividends) a one-day
  -- jump is most likely a change of the ADS:share ratio, which no source records: adr_ratio_change, with the
  -- nearest clean ratio as a suggested 'add' (never applied automatically)
  SELECT CASE WHEN is_adr AND days = 1 THEN 'adr_ratio_change' ELSE 'unexplained_jump' END, 'warn', symbol, d0,
    'prices_adjusted',
    json_object('days', days, 'last_day', last_day, 'returns', returns, 'implied_ratio', round(implied, 4),
                'jump', CASE WHEN days = 1 THEN round(1 + ret0, 4) END,
                'clean_ratio', CASE WHEN is_adr AND days = 1 THEN clean END, 'adr', is_adr)::VARCHAR,
    CASE WHEN is_adr AND days = 1
         THEN ov_line(symbol, d0, CASE WHEN clean < 1 THEN 'reverse_split' ELSE 'split' END, 'add', clean, NULL,
                      'ADR ratio change? verify the depositary notice')
         WHEN days = 1 AND abs(ln(1 + ret0)) > ln(1.4)
         THEN ov_line(symbol, d0, CASE WHEN ret0 > 0 THEN 'reverse_split' ELSE 'split' END, 'add',
                      implied, NULL, 'only if a split: verify (news, share count)') END
  FROM (
    SELECT g.*, (SELECT arg_min(c, abs(ln(g.implied / c))) FROM (
                   SELECT unnest(list_concat(r, list_transform(r, lambda x: 1 / x))) AS c
                   FROM (SELECT {INFER_RATIOS}::DOUBLE[] AS r))) AS clean
    FROM (
      SELECT symbol, min(trade_date) AS d0, max(trade_date) AS last_day, count(*) AS days,
        list(round(ret, 3) ORDER BY trade_date) AS returns, min(ret) AS ret0,
        CASE WHEN count(*) = 1 THEN 1 / (1 + min(ret)) END AS implied,
        symbol IN (SELECT symbol FROM adr) AS is_adr
      FROM (
        SELECT r.*, r.n - row_number() OVER (PARTITION BY r.symbol ORDER BY r.n) AS grp FROM adj_ret r
        WHERE abs(r.ret) > 0.45
          -- not evidence of a missed event: warrants and rights (they swing 45% on their own), and sub-$1 bars
          -- (one tick is 45%) unless the move is up 90%+, the size of a 1:2 or bigger reverse split. ADRs stay in.
          AND (r.symbol IN (SELECT symbol FROM adr)
               OR (r.symbol NOT IN (SELECT symbol FROM wr) AND (r.prev_close >= 1 OR r.ret >= 0.9)))
          AND NOT EXISTS (
          SELECT 1 FROM ev_bar e WHERE e.symbol = r.symbol AND abs(e.n - r.n) <= 10
            AND (e.status = 'flagged' OR e.family IN ('split', 'spin_off', 'rights', 'unit_split', 'reorganization')
                 OR e.event_type IN ('special_dividend', 'return_of_capital', 'capital_gain') OR e.event_type IN {TERM_T})))
      GROUP BY symbol, grp) g)
  UNION ALL
  -- a split whose listed options show no successor at all although 5+ of them traded in the 4 days before ex_date:
  -- OCC adjusted nothing we can see, so the split record (ratio, date, or the split itself) is suspect; 14 days on,
  -- so the successors had time to trade (option_successors.py builds the table first)
  SELECT 'option_successor_missing', 'warn', ticker, ex_date, 'option_split_successors',
    json_object('ratio', ratio, 'split_source', any_value(split_source), 'old_contracts', count(*),
                'traded_last_4_days', count(*) FILTER (WHERE ex_date - old_last_session <= 4),
                'hint', 'no relisted, adjusted-root or unadjusted successor traded within 45 days; check the split '
                        || 'ratio and date (OCC memo), or whether it was a split at all')::VARCHAR, NULL
  FROM {{oss}} WHERE ex_date <= current_date - 14
  GROUP BY ticker, ex_date, ratio
  HAVING count(*) FILTER (WHERE method <> 'none') = 0 AND count(*) FILTER (WHERE ex_date - old_last_session <= 4) >= 5
  UNION ALL
  -- bronze rows silver excludes (contracts reject rules; one warn per table and rule) or flags; see contract_counts
  SELECT CASE WHEN action = 'reject' THEN 'bronze_excluded' ELSE 'contract_flag' END,
    CASE WHEN action = 'reject' THEN 'warn' ELSE 'info' END, NULL, NULL::DATE, table_name,
    json_object('rule', rule, 'action', action, 'rows', rows)::VARCHAR, NULL
  FROM contract_counts WHERE rows > 0)
SELECT md5(concat_ws('|', issue_type, coalesce(symbol, json_extract_string(details, '$.rule'), ''),
                     coalesce(event_date::VARCHAR, ''), coalesce(table_name, ''))) AS issue_id, *
FROM i
QUALIFY row_number() OVER (PARTITION BY issue_id ORDER BY details) = 1'''

# Merge the current issues with the stored ones: first_seen kept, undetected issues resolved, overridden ones marked.
ISSUES_MERGE = '''
WITH o AS (SELECT * FROM lake.data_issues),
ov AS (SELECT DISTINCT upper(symbol) AS symbol, ex_date FROM {ov}),
c AS (
  SELECT c.*, EXISTS (SELECT 1 FROM ov WHERE ov.symbol = c.symbol AND abs(ov.ex_date - c.event_date) <= 3) AS has_ov
  FROM cur_issues c)
SELECT coalesce(c.issue_id, o.issue_id) AS issue_id, coalesce(c.issue_type, o.issue_type) AS issue_type,
  coalesce(c.severity, o.severity) AS severity, coalesce(c.symbol, o.symbol) AS symbol,
  coalesce(c.event_date, o.event_date) AS event_date, coalesce(c.table_name, o.table_name) AS table_name,
  coalesce(c.details, o.details) AS details, coalesce(c.suggested_override, o.suggested_override) AS suggested_override,
  CASE WHEN c.issue_id IS NOT NULL THEN
         CASE WHEN c.has_ov THEN 'overridden' WHEN c.issue_type = 'inferred_high' THEN 'auto_applied' ELSE 'open' END
       WHEN o.status IN ('resolved', 'overridden') THEN o.status
       WHEN EXISTS (SELECT 1 FROM ov WHERE ov.symbol = o.symbol AND abs(ov.ex_date - o.event_date) <= 3) THEN 'overridden'
       ELSE 'resolved' END AS status,
  coalesce(o.first_seen, now()) AS first_seen,
  CASE WHEN c.issue_id IS NOT NULL THEN now() ELSE o.last_seen END AS last_seen,
  CASE WHEN c.issue_id IS NOT NULL THEN NULL WHEN o.status IN ('resolved', 'overridden') THEN o.resolved_at
       ELSE now() END AS resolved_at,
  o.issue_id IS NULL AS is_new, o.status IN ('resolved', 'overridden') AND c.issue_id IS NOT NULL AS reopened,
  c.issue_id IS NULL AND o.status NOT IN ('resolved', 'overridden') AS newly_resolved
FROM c FULL OUTER JOIN o ON o.issue_id = c.issue_id'''

DATA_ISSUE_COLUMNS = ('issue_id, issue_type, severity, symbol, event_date, table_name, details, suggested_override, '
                      'status, first_seen, last_seen, resolved_at')

# ---------------------------------------------------------------- orchestration helpers
def rebuild(lake: Lake, table: str, sql: str, log: Callable[..., Any] = print):
    """Replace lake.<table> with `sql` in one transaction (readers never see it half-built). Commit conflicts rerun
    it (6 tries, 5, 10, ... s apart); any other error rolls back and raises (gold_build.replace)."""
    t = time.time()
    gold_build.replace(lake.db, f'lake.{table}', sql, attempts=6, wait=5, log=log)
    n = lake.db.execute(f'SELECT count(*) FROM lake.{table}').fetchall()[0][0]
    log(f'{table}: {n:,} rows ({time.time() - t:.0f}s)')
    return n


def _fmt(sql: str, src: dict[str, str] | None):
    for k, v in {**SOURCES, **(src or {})}.items():
        sql = sql.replace('{' + k + '}', v)
    return sql


def run_steps(db: duckdb.DuckDBPyConnection, steps: Iterable[tuple[str, str]], src: dict[str, str] | None = None, log: Callable[..., Any] = print):
    """Materialize each (name, sql) as a TEMP table; returns {name: seconds}."""
    for m in MACROS:
        db.execute(m)
    timings = {}
    for name, sql in steps:
        t = time.time()
        db.execute(f'CREATE OR REPLACE TEMP TABLE {name} AS {_fmt(sql, src)}')
        timings[name] = time.time() - t
        n = db.execute(f'SELECT count(*) FROM temp.{name}').fetchall()[0][0]
        log(f'  {name}: {n:,} rows ({timings[name]:.1f}s)')
    return timings


def read_overrides(path: str | Path = OVERRIDES_CSV):
    """overrides/corporate_events.csv -> rows for lake.event_overrides. Lines starting with # are comments."""
    if not Path(path).exists():
        return []
    with open(path, newline='') as f:
        lines = [ln for ln in f if ln.strip() and not ln.lstrip().startswith('#')]
    rows = []
    for i, rec in enumerate(csv.DictReader(lines), start=2):
        rec = {k.strip(): (v or '').strip() for k, v in rec.items() if k}
        sym, op, et = rec.get('symbol', '').upper(), rec.get('op', ''), rec.get('event_type', '')
        if not sym or not rec.get('ex_date') or op not in ('add', 'set', 'suppress') or et not in events.EVENT_TYPES:
            raise ValueError(f'{path}: bad override line {i}: {rec}')
        rows.append((sym, rec['ex_date'], et, op, rec.get('share_ratio') or None, rec.get('cash_amount') or None,
                     rec.get('other_symbol') or None, rec.get('other_ratio') or None, rec.get('terminal_cash') or None,
                     rec.get('note') or None, time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())))
    return rows


def load_overrides(lake: Lake, path: str | Path = OVERRIDES_CSV, log: Callable[..., Any] = print):
    """Full rebuild of lake.event_overrides from the CSV (last line wins per key)."""
    lake.db.execute('SELECT 1').fetchall()  # DuckDB 2.0: register() refuses while a caller left a result unfetched
    lake.db.register('override_rows', typed_batch('event_overrides', read_overrides(path)))
    try:
        return rebuild(lake, 'event_overrides', '''SELECT * FROM override_rows
            QUALIFY row_number() OVER (PARTITION BY symbol, ex_date, event_type, op ORDER BY loaded_at) = 1''', log)
    finally:
        lake.db.unregister('override_rows')


def resolve(db: duckdb.DuckDBPyConnection, src: dict[str, str] | None = None, log: Callable[..., Any] = print):
    """Build temp.ce_full (resolved events) on `db`. Returns step timings."""
    return run_steps(db, STEPS, src, log)


# Bronze tables too big to rescan every run; scripts/check_data.py covers them (the minute tables on sampled
# sessions, contracts.SAMPLED). The two minute tables cost ~219 s of every derive.py run before 2026-11-29.
CONTRACT_SKIP = ('option_bars', 'financial_facts', 'option_bars_1m', 'stock_bars_1m')


def contract_counts(db: duckdb.DuckDBPyConnection, extra: Iterable[tuple[Any, ...]] = (), log: Callable[..., Any] = print):
    """temp.contract_counts (table_name, rule, action, rows): rows per contracts.py rule, one scan per table, over the
    rows as silver sees them (bronze normalized; silver.events_* as built). Reject rules count the bronze rows silver
    leaves out (issue 'bronze_excluded', warn: a source quirk), flag rules the rows it keeps with a flag ('contract_flag'). `extra` adds
    (table_name, rule, action, rows) tuples: events.build_silver_events' rejects (its tables are rebuilt without
    them, so the scan here finds none). Tables in CONTRACT_SKIP are left to scripts/check_data.py."""
    from stock_lake.core import contracts
    rows = [tuple(x) for x in extra]
    have = {t if s == 'main' else f'{s}.{t}' for s, t in db.execute(
        "SELECT schema_name, table_name FROM duckdb_tables() WHERE database_name = 'lake'").fetchall()}
    by_table = {}
    for r in contracts.RULES:
        if r.table in have and r.table not in CONTRACT_SKIP:
            by_table.setdefault(r.table, []).append(r)
    t = time.time()
    for table, rs in by_table.items():
        cols = ', '.join(f'count(*) FILTER (WHERE coalesce(({r.where}), false))' for r in rs)
        try:
            counts = db.execute(f'SELECT {cols} FROM {contracts.source_sql(table)}').fetchall()[0]
        except duckdb.Error as exc:  # a rule that no longer binds must not stop the run
            log(f'  contract_counts: {table} skipped ({str(exc).splitlines()[0]})')
            continue
        rows += [(table, r.name, r.action, n) for r, n in zip(rs, counts)]
    db.execute('CREATE OR REPLACE TEMP TABLE contract_counts (table_name VARCHAR, rule VARCHAR, action VARCHAR, rows BIGINT)')
    if rows:
        db.executemany('INSERT INTO contract_counts VALUES (?, ?, ?, ?)', rows)
    log(f'  contract_counts: {sum(1 for r in rows if r[3]):,} rules hit ({time.time() - t:.1f}s)')


def detect_issues(db: duckdb.DuckDBPyConnection, src: dict[str, str] | None = None, log: Callable[..., Any] = print, extra_counts: Iterable[tuple[Any, ...]] = ()):
    """Build temp.cur_issues from the resolved events (needs resolve() first). Returns step timings."""
    timings = run_steps(db, ISSUE_STEPS, src, log)
    t = time.time()
    contract_counts(db, extra_counts, log)
    timings['contract_counts'] = time.time() - t
    t = time.time()
    db.execute('CREATE OR REPLACE TEMP TABLE cur_issues AS ' + _fmt(ISSUES_SQL, src))
    timings['cur_issues'] = time.time() - t
    log(f"  cur_issues: {db.execute('SELECT count(*) FROM cur_issues').fetchall()[0][0]:,} rows ({timings['cur_issues']:.1f}s)")
    return timings


def merge_issues(lake: Lake, src: dict[str, str] | None = None, log: Callable[..., Any] = print, issues_log: str | Path | None = None):
    """Merge temp.cur_issues into lake.data_issues; print the summary; append new issues to issues_log."""
    db = lake.db
    db.execute('CREATE OR REPLACE TEMP TABLE issues_merged AS ' + _fmt(ISSUES_MERGE, src))
    rebuild(lake, 'data_issues', f'SELECT {DATA_ISSUE_COLUMNS} FROM issues_merged', log)
    new, reopened, resolved = db.execute('''SELECT count(*) FILTER (WHERE is_new), count(*) FILTER (WHERE reopened),
        count(*) FILTER (WHERE newly_resolved) FROM issues_merged''').fetchall()[0]
    log(f'issues: {new:,} new, {reopened:,} reopened, {resolved:,} resolved')
    for typ, sev, status, n, n_new, _ in db.execute('''
        SELECT issue_type, severity, status, count(*) AS n, count(*) FILTER (WHERE is_new) AS n_new,
          CASE severity WHEN 'error' THEN 0 WHEN 'warn' THEN 1 ELSE 2 END AS sev_rank FROM issues_merged
        WHERE status IN ('open', 'auto_applied', 'overridden') GROUP BY 1, 2, 3 ORDER BY sev_rank, n DESC''').fetchall():
        log(f'  {sev:5} {typ:24} {status:12} {n:7,}  ({n_new:,} new)')
    if issues_log and new:
        rows = db.execute('''SELECT severity, issue_type, coalesce(symbol, table_name), event_date, details,
            suggested_override FROM issues_merged WHERE is_new ORDER BY severity, issue_type, symbol''').fetchall()
        stamp = time.strftime('%F %T')
        Path(issues_log).parent.mkdir(parents=True, exist_ok=True)
        with open(issues_log, 'a') as f:
            for r in rows:
                f.write(f'{stamp} NEW {r[0]} {r[1]} {r[2]} {r[3]} {r[4]}' + (f' | override: {r[5]}' if r[5] else '') + '\n')
    return {'new': new, 'reopened': reopened, 'resolved': resolved}


def summary(db: duckdb.DuckDBPyConnection, log: Callable[..., Any] = print):
    """Counts by event_type x confidence x status, and inferred applied vs flagged."""
    for et, conf, status, n in db.execute('''SELECT event_type, confidence, status, count(*) FROM ce_full
                                             GROUP BY ALL ORDER BY 1, 4 DESC''').fetchall():
        log(f'  {et:18} {conf:14} {status:10} {n:9,}')
    return db.execute('''SELECT count(*) FILTER (WHERE status = 'applied'), count(*) FILTER (WHERE status = 'flagged')
                         FROM ce_full WHERE sources = 'inferred' ''').fetchall()[0]


def compare_inferred(db: duckdb.DuckDBPyConnection):
    """What became of the splits the previous split_history inferred (temp.old_inferred: symbol, ex_date).
    Returns {'applied': n, 'flagged': n, 'not a candidate': n}."""
    rows = db.execute('''
        SELECT coalesce(c.status, 'not a candidate'), count(*) FROM old_inferred o
        LEFT JOIN (SELECT * FROM ce_full WHERE family = 'split') c ON c.symbol = o.symbol AND abs(c.ex_date - o.ex_date) <= 3
        GROUP BY 1''').fetchall()
    return dict(rows)


def evidence(row_json: str | None):
    return json.loads(row_json) if row_json else {}
