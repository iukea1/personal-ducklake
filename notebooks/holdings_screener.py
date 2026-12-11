import marimo

__generated_with = "0.26.0"
app = marimo.App(width="medium")


@app.cell
def _():
    # The markets catalog attached READ_ONLY as `lake` with the read-only lake_ro credentials (deploy/notebooks.env),
    # as in lake_starter.py. LAKE_NOTEBOOK_LOCAL=1 (scratch tests only) attaches the local SQLite lake instead.
    import os
    from pathlib import Path

    import marimo as mo
    from lakekit import reader
    from stock_lake.domain import MARKETS

    local = os.getenv("LAKE_NOTEBOOK_LOCAL") == "1"
    if not local and not MARKETS.pg_dsn():
        raise RuntimeError("no DUCKLAKE_PG in this container's env: is deploy/notebooks.env in place?")
    data_dir = Path(os.getenv("DATA_DIR", "data"))
    db = reader.open(
        MARKETS,
        require_shared=not local,
        roots={MARKETS.name: MARKETS.local_root(data_dir)},
        memory_limit=os.getenv("DUCKDB_MEMORY_LIMIT", "4GB"),
    )
    mo.md(
        "**Holdings option screener**: covered-call and short-put candidates on the holdings in "
        "`overrides/holdings.csv`, from the gold table `lake.holdings_option_candidates` (rebuilt every weekday "
        "morning after `option_greeks_daily`). Premiums are the session's last trade, not a quote: check volume "
        "and open interest before acting."
    )
    return db, mo


@app.cell
def _(mo):
    strategy = mo.ui.dropdown(
        options={"both": "both", "covered calls": "covered_call", "short puts": "short_put"},
        value="both",
        label="Strategy",
    )
    skip_earnings = mo.ui.checkbox(value=False, label="Hide candidates with earnings before expiry")
    min_oi = mo.ui.number(start=0, stop=100000, step=50, value=0, label="Min open interest")
    mo.hstack([strategy, skip_earnings, min_oi], justify="start")
    return min_oi, skip_earnings, strategy


@app.cell
def _(db, min_oi, mo, skip_earnings, strategy):
    # Sorted by annualized yield on the underlying. earnings_flag: 'EARNINGS <timing>' = the next report lands before
    # expiry.
    _params = [strategy.value, strategy.value, skip_earnings.value, int(min_oi.value or 0)]
    candidates = db.execute(
        """
        SELECT as_of_date, symbol, strategy, target_dte, target_delta, contract, expiration, dte, strike, spot,
               round(otm_pct * 100, 1) AS otm_pct, premium, round(premium_per_day, 3) AS premium_per_day,
               round(yield_ann * 100, 1) AS yield_ann_pct, round(yield_on_strike_ann * 100, 1) AS yield_strike_pct,
               round(delta, 3) AS delta, round(iv, 3) AS iv, contract_volume, open_interest, round_lots,
               round(iv30, 3) AS iv30, round(iv_rank_252, 2) AS iv_rank, round(rv20, 3) AS rv20,
               next_earnings_date,
               CASE WHEN earnings_in_life THEN 'EARNINGS ' || earnings_timing ELSE '' END AS earnings_flag
        FROM lake.holdings_option_candidates
        WHERE (? = 'both' OR strategy = ?)
          AND NOT (? AND earnings_in_life)
          AND coalesce(open_interest, 0) >= ?
        ORDER BY yield_ann DESC
        """,
        _params,
    ).df()
    mo.vstack([
        mo.md(f"{len(candidates)} candidates as of **{str(candidates['as_of_date'].max())[:10] if len(candidates) else 'n/a'}**"),
        mo.ui.table(candidates, page_size=25, selection=None),
    ])
    return (candidates,)


@app.cell
def _(db, mo):
    # One line per holding: vol regime and the next report.
    per_holding = mo.sql(
        """
        SELECT symbol, any_value(shares) AS shares, any_value(spot) AS spot, round(any_value(iv30), 3) AS iv30,
               round(any_value(iv_rank_252), 2) AS iv_rank, round(any_value(rv20), 3) AS rv20,
               round(any_value(iv30) - any_value(rv20), 3) AS iv_minus_rv,
               any_value(next_earnings_date) AS next_earnings, bool_or(earnings_in_life) AS earnings_in_any_life,
               round(max(yield_ann) FILTER (WHERE kind = 'C') * 100, 1) AS best_call_yield_pct,
               round(max(yield_ann) FILTER (WHERE kind = 'P') * 100, 1) AS best_put_yield_pct
        FROM lake.holdings_option_candidates
        GROUP BY symbol
        ORDER BY symbol
        """,
        engine=db,
    )
    return


if __name__ == "__main__":
    app.run()
