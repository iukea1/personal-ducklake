"""Audit of the prices_adjusted suspect_jump rule: label every flagged day, score candidate rules (read-only).

    .venv/bin/python research/jump_rule_audit/report.py               # full report (~1 min)
    .venv/bin/python research/jump_rule_audit/report.py --headline    # only the tables README.md quotes
    .venv/bin/python research/jump_rule_audit/report.py --as-of 2026-12-03

Attaches the prod lake READ_ONLY and sandboxed (research/_lake.py). build.sql creates TEMP tables only. The pick is
computed from the TRAIN half by the rule fixed in PLAN.md and then scored once on the HOLDOUT half.
"""
import argparse
import importlib.util
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from research._lake import connect  # noqa: E402

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location('premium_report', HERE.parent / 'premium_iv_filters' / 'report.py')
P = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(P)
q = P.q

RULES = [('R0', 'false'), ('R1', 'keep_r1'), ('R2', 'keep_r2'), ('R3', 'keep_r3'), ('R4', 'keep_r4')]


def rules_sql(where):
    parts = []
    for name, keep in RULES:
        parts.append(f"""
SELECT '{name}' AS rule,
  count(*) FILTER (WHERE label = 'REAL') AS n_real,
  count(*) FILTER (WHERE label = 'REAL' AND {keep}) AS real_kept,
  count(*) FILTER (WHERE not_real) AS n_not_real,
  count(*) FILTER (WHERE not_real AND {keep}) AS not_real_kept,
  count(*) FILTER (WHERE label = 'UNKNOWN') AS n_unknown,
  count(*) FILTER (WHERE label = 'UNKNOWN' AND {keep}) AS unknown_kept
FROM labeled WHERE {where}""")
    return f"""
WITH c AS ({' UNION ALL '.join(parts)}),
d AS (SELECT *, real_kept / nullif(n_real, 0) AS recall, not_real_kept / nullif(n_not_real, 0) AS leak FROM c)
SELECT rule, n_real, real_kept, round(100 * recall, 1) AS recall_pct, n_not_real, not_real_kept,
  round(100 * leak, 2) AS leak_pct,
  round(100 * (leak + 1.96 * 1.96 / (2 * n_not_real) + 1.96 * sqrt(leak * (1 - leak) / n_not_real
        + 1.96 * 1.96 / (4 * n_not_real * n_not_real))) / (1 + 1.96 * 1.96 / n_not_real), 2) AS leak_wilson_hi_pct,
  n_unknown, round(100 * unknown_kept / nullif(n_unknown, 0), 1) AS unknown_kept_pct
FROM d ORDER BY rule"""


def pick(db):
    """The fixed rule: highest TRAIN recall with leak <= 2%; recall ties within 2 pp go to the simpler (lower) rule."""
    rows = db.execute(rules_sql('is_train')).fetchall()
    ok = [(r[0], r[3] or 0.0) for r in rows if r[0] != 'R0' and r[6] is not None and r[6] <= 2.0]
    if not ok:
        return 'R0'
    best = max(rec for _, rec in ok)
    return min(name for name, rec in ok if rec >= best - 2.0)


def headline(db):
    q(db, 'Labels by half (all flagged days)', """
    SELECT CASE WHEN is_train THEN 'TRAIN' ELSE 'HOLDOUT' END AS half, label, count(*) n,
      round(100 * count(*) / sum(count(*)) OVER (PARTITION BY is_train), 1) AS pct,
      count(*) FILTER (WHERE NOT is_penny) AS n_ge_5usd
    FROM labeled GROUP BY is_train, label ORDER BY 1 DESC, 2""")
    q(db, 'TRAIN: candidate rules (keep = not zeroed)', rules_sql('is_train'))
    p = pick(db)
    print(f'\nPICK (fixed rule on TRAIN): {p}', flush=True)
    q(db, f'HOLDOUT: candidate rules, verdict on the pick {p}', rules_sql('NOT is_train'))
    q(db, 'HOLDOUT, closes >= $5 only (descriptive)', rules_sql('NOT is_train AND NOT is_penny'))
    return p


def report(db):
    p = headline(db)
    keep = dict(RULES)[p]
    q(db, 'Impact, both halves: abs log return on REAL days zeroed by R0 and kept by the pick', f"""
    SELECT is_penny, count(*) AS real_days, round(sum(abs(ln(1 + return_tr))), 1) AS sum_abs_log_ret,
      count(*) FILTER (WHERE {keep}) AS kept_by_pick, round(sum(abs(ln(1 + return_tr))) FILTER (WHERE {keep}), 1) AS kept_abs_log_ret
    FROM labeled WHERE label = 'REAL' GROUP BY ALL ORDER BY ALL""")
    q(db, f'Largest not-real days the pick {p} would keep (what a leak injects), both halves', f"""
    SELECT symbol, trade_date, label, round(prev_close, 4) prev_close, round(close, 4) close, round(next_close, 4) next_close,
      round(100 * return_tr, 0) ret_pct, round(vr, 1) vr, round(ln_sh, 2) ln_sh
    FROM labeled WHERE not_real AND {keep} ORDER BY abs(ln(1 + return_tr)) DESC LIMIT 10""")
    q(db, 'Largest REAL days (eyeball check: buyouts, biotech, squeezes?)', """
    SELECT symbol, trade_date, round(prev_close, 2) prev_close, round(close, 2) close, round(next_close, 2) next_close,
      round(100 * return_tr, 0) ret_pct, round(vr, 1) vr, round(ln_sh, 3) ln_sh, is_train
    FROM labeled WHERE label = 'REAL' AND NOT is_penny ORDER BY abs(return_tr) DESC LIMIT 12""")
    q(db, 'Leak by not-real subtype and direction, both halves (descriptive)', """
    SELECT label, return_tr > 0 AS up, count(*) n, round(median(vr), 1) med_vr,
      round(100 * avg(keep_r1::INT), 1) AS r1_keeps_pct, round(100 * avg(keep_r3::INT), 1) AS r3_keeps_pct,
      round(100 * avg(is_penny::INT), 1) AS penny_pct
    FROM labeled WHERE not_real GROUP BY ALL ORDER BY ALL""")
    q(db, 'SPLIT examples (largest), both halves', """
    SELECT symbol, trade_date, round(prev_close, 3) prev_close, round(close, 3) close, round(next_close, 3) next_close,
      round(vr, 1) vr, round(ln_sh, 2) ln_sh, round(ln_raw, 2) ln_raw
    FROM labeled WHERE label = 'SPLIT' ORDER BY abs(ln_raw) DESC LIMIT 8""")
    q(db, 'Volume ratio distribution by label (median, p10, p90)', """
    SELECT label, count(*) n, round(median(vr), 2) med_vr, round(quantile_cont(vr, 0.1), 2) p10, round(quantile_cont(vr, 0.9), 2) p90,
      round(100 * avg((vr IS NULL)::INT), 1) AS pct_no_vr
    FROM labeled GROUP BY 1 ORDER BY 1""")
    q(db, 'Labels by year (both halves)', """
    SELECT year(trade_date) yr, count(*) n, count(*) FILTER (WHERE label = 'REAL') real,
      count(*) FILTER (WHERE label = 'SPLIT') split, count(*) FILTER (WHERE label = 'BAD') bad,
      count(*) FILTER (WHERE label = 'ADJ') adj, count(*) FILTER (WHERE label = 'UNKNOWN') unknown
    FROM labeled GROUP BY 1 ORDER BY 1""")
    q(db, 'Named case: MRNA 2026-08-19', """
    SELECT symbol, trade_date, label, prev_close, close, next_close, round(vr, 1) vr, round(ln_sh, 3) ln_sh,
      sh_before_asof, sh_after_asof, keep_r1, keep_r2, keep_r3, keep_r4
    FROM labeled WHERE symbol = 'MRNA' AND trade_date = DATE '2026-08-19'""")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--as-of', default='2026-12-03', help='last session included (default: the published run)')
    ap.add_argument('--headline', action='store_true', help='print only the headline tables')
    ap.add_argument('--memory', default='6GB', help='DuckDB memory_limit (default 6GB)')
    a = ap.parse_args()
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', a.as_of):
        sys.exit('--as-of must be YYYY-MM-DD')
    db = connect(a.memory)
    try:
        P.snapshot(db)
        P.run_sql_file(db, HERE / 'build.sql', a.as_of)
        if a.headline:
            headline(db)
        else:
            report(db)
    finally:
        db.close()


if __name__ == '__main__':
    main()
