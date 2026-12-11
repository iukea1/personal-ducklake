"""Likelihood of $10-15k a month from the $1M PM SPX put rule: synthesis of rounds 1-3 (see PLAN.md).

Reads only the committed monthly CSVs of the earlier rounds (no lake access). Writes summary.csv and prints the
tables the README quotes.

    .venv/bin/python research/spx_put_likelihood/likelihood.py
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
R = HERE.parent
SEED, REPS, BLOCK = 20261206, 10_000, 6
HORIZONS = (12, 36, 60)
DELTAS = (4, 8, 16, 25, 32)


def load() -> dict[str, pd.DataFrame]:
    """Return {series name: frame(month, net, econ, seg)}, months in order."""
    c = duckdb.connect()
    r3 = c.sql(f"""select run, delta, variant, month, net, econ
                   from read_csv_auto('{R}/spx_put_real_quotes/monthly.csv')
                   where excluded = 0 and run similar to '(TRAIN|HOLDOUT)_[0-9]+_.*'""").df()
    r1 = c.sql(f"""select "window" w, delta, month, net, mtm as econ
                   from read_csv_auto('{R}/spx_put_income/monthly.csv')
                   where schedule = 'S1' and pm_move = 0.15 and month < '2026-12'
                     and ((engine = 'A' and underlying = 'SPY' and "window" = 'A_SPY')
                       or (engine = 'B' and "window" in ('TRAIN', 'HOLDOUT', 'OVERLAP')))""").df()
    out: dict[str, pd.DataFrame] = {}
    for d in DELTAS:
        a = r3[(r3.delta == d) & (r3.variant == "base")][["month", "net", "econ"]]
        b = r1[(r1.w == "A_SPY") & (r1.delta == d)][["month", "net", "econ"]]
        out[f"real {d}Δ base (2010-26)"] = pd.concat([a, b])
        out[f"real {d}Δ base (2010-23 only)"] = a.copy()
        m = r1[(r1.w != "A_SPY") & (r1.delta == d)][["month", "net", "econ"]]
        out[f"model {d}Δ base (2000-26)"] = m
    for v, label in (("notp", "no take profit"), ("uroll", "user roll"), ("uroll+sl200", "roll + 2× stop"),
                     ("mart", "martingale")):
        a = r3[(r3.delta == 16) & (r3.variant == v)][["month", "net", "econ"]]
        out[f"real 16Δ {label} (2010-23)"] = a
    for k, f in out.items():
        f = f.sort_values("month").reset_index(drop=True)
        p = pd.PeriodIndex(f.month, freq="M")
        f["seg"] = np.r_[0, np.cumsum(np.diff(p.asi8) != 1)]   # a new segment after any missing month
        out[k] = f
    return out


def boot_paths(seg: np.ndarray, n: int, rng: np.random.Generator) -> np.ndarray:
    """Stationary block bootstrap: REPS index paths of length n, blocks kept inside one segment."""
    idx = np.arange(len(seg))
    seg_end = pd.Series(idx).groupby(seg).transform("max").to_numpy()
    paths = np.empty((REPS, n), dtype=np.int64)
    for r in range(REPS):
        i, row = 0, paths[r]
        while i < n:
            s = rng.integers(len(seg))
            L = min(rng.geometric(1 / BLOCK), n - i, seg_end[s] - s + 1)
            row[i:i + L] = idx[s:s + L]
            i += L
    return paths


def max_dd(x: np.ndarray) -> np.ndarray:
    """Worst fall of cumulative economic P&L from its running peak (start = 0), per path; positive $."""
    cum = np.cumsum(x, axis=1)
    peak = np.maximum.accumulate(np.maximum(cum, 0), axis=1)
    return (peak - cum).max(axis=1)


def stats(name: str, f: pd.DataFrame, rng: np.random.Generator) -> dict[str, Any]:
    net, econ, seg = f.net.to_numpy(), f.econ.to_numpy(), f.seg.to_numpy()
    row: dict[str, Any] = {
        "series": name, "months": len(f), "first": f.month.iloc[0], "last": f.month.iloc[-1],
        "mean": net.mean(), "median": np.median(net), "p_ge10": (net >= 10_000).mean(),
        "p_ge15": (net >= 15_000).mean(), "p_neg": (net < 0).mean(), "p_le_m100": (net <= -100_000).mean(),
        "worst": net.min(), "worst_month": f.month.iloc[int(net.argmin())],
    }
    one = boot_paths(seg, len(f), rng)                      # interval for the one-month probabilities
    for k, thr in (("p_ge10", 10_000), ("p_ge15", 15_000)):
        p = (net[one] >= thr).mean(axis=1)
        row[f"{k}_lo"], row[f"{k}_hi"] = np.quantile(p, [0.05, 0.95])
    m = net[one].mean(axis=1)
    row["mean_lo"], row["mean_hi"] = np.quantile(m, [0.05, 0.95])
    for h in HORIZONS:
        paths = boot_paths(seg, h, rng)
        avg = net[paths].mean(axis=1)
        row[f"h{h}_ge10"] = (avg >= 10_000).mean()
        row[f"h{h}_ge15"] = (avg >= 15_000).mean()
        row[f"h{h}_lt0"] = (avg < 0).mean()
        if h == 60:
            dd = max_dd(econ[paths])
            row["h60_dd250"] = (dd >= 250_000).mean()
            row["h60_dd500"] = (dd >= 500_000).mean()
            row["h60_dd_med"] = np.median(dd)
            lo = np.quantile(avg, 0.05)
            row["h60_avg_p05"], row["h60_avg_p50"], row["h60_avg_p95"] = lo, np.median(avg), np.quantile(avg, .95)
    row["acct_mean10"] = 1e6 * 10_000 / net.mean() if net.mean() > 0 else float("nan")
    row["acct_mean15"] = 1e6 * 15_000 / net.mean() if net.mean() > 0 else float("nan")
    row["acct_med10"] = 1e6 * 10_000 / np.median(net) if np.median(net) > 0 else float("nan")
    return row


def k(x: float) -> str:
    return f"{x / 1000:+.1f}k".replace("+", "") if abs(x) < 1e6 else f"{x / 1e6:.1f}M"


def pct(x: float) -> str:
    return f"{100 * x:.0f}%"


def main() -> None:
    series = load()
    rng = np.random.default_rng(SEED)
    rows = [stats(n, f, rng) for n, f in series.items()]
    df = pd.DataFrame(rows)
    df.round(4).to_csv(HERE / "summary.csv", index=False)

    print("| series | months | mean (90% CI) | median | P(month ≥ 10k) (90% CI) | P(≥ 15k) | P(< 0) | "
          "P(≤ −100k) | worst |")
    print("|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        print(f"| {r['series']} | {r['months']} | {k(r['mean'])} ({k(r['mean_lo'])} to {k(r['mean_hi'])}) | "
              f"{k(r['median'])} | {pct(r['p_ge10'])} ({pct(r['p_ge10_lo'])}-{pct(r['p_ge10_hi'])}) | "
              f"{pct(r['p_ge15'])} | {pct(r['p_neg'])} | {pct(r['p_le_m100'])} | "
              f"{k(r['worst'])} ({r['worst_month']}) |")
    print()
    print("| series | 1y avg ≥ 10k | 3y ≥ 10k | 5y ≥ 10k | 5y ≥ 15k | 1y avg < 0 | 5y avg p5 / p50 / p95 | "
          "5y DD ≥ 250k | 5y DD ≥ 500k | acct for 10k mean / median |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        print(f"| {r['series']} | {pct(r['h12_ge10'])} | {pct(r['h36_ge10'])} | {pct(r['h60_ge10'])} | "
              f"{pct(r['h60_ge15'])} | {pct(r['h12_lt0'])} | {k(r['h60_avg_p05'])} / {k(r['h60_avg_p50'])} / "
              f"{k(r['h60_avg_p95'])} | {pct(r['h60_dd250'])} | {pct(r['h60_dd500'])} | "
              f"{k(r['acct_mean10'])} / {k(r['acct_med10'])} |")


if __name__ == "__main__":
    main()
