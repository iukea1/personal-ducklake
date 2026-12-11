import marimo

__generated_with = "0.26.0"
app = marimo.App(width="medium")


@app.cell
def _():
    # Every catalog with a shared Postgres catalog in this container's env, attached READ_ONLY (markets as `lake`,
    # web as `web`). The credentials are the read-only lake_ro ones (deploy/notebooks.env): a write is refused by
    # Postgres and S3 whatever a cell does. LAKE_NOTEBOOK_LOCAL=1 (scratch tests only) attaches the local SQLite lakes
    # under DATA_DIR instead.
    import os
    from pathlib import Path

    import marimo as mo
    from lakekit import reader
    from stock_lake.domain import DOMAINS

    local = os.getenv("LAKE_NOTEBOOK_LOCAL") == "1"
    doms = list(DOMAINS.values()) if local else [d for d in DOMAINS.values() if d.pg_dsn()]
    if not doms:
        raise RuntimeError("no DUCKLAKE_PG in this container's env: is deploy/notebooks.env in place?")
    data_dir = Path(os.getenv("DATA_DIR", "data"))
    db = reader.open(
        doms,
        require_shared=not local,
        roots={d.name: d.local_root(data_dir) for d in doms},
        memory_limit=os.getenv("DUCKDB_MEMORY_LIMIT", "4GB"),
    )
    mo.md(
        "Attached read-only: "
        + ", ".join(f"**{d.name}** as `{d.alias}`" for d in doms)
        + ". Filter by symbol and date: `lake.option_bars` alone holds billions of rows."
    )
    return db, mo


@app.cell
def _(db, mo):
    # Markets: KO's last 10 sessions, split- and dividend-adjusted (gold view lake.prices_adjusted).
    ko = mo.sql(
        f"""
        SELECT trade_date, close, close_adj, return_tr
        FROM lake.prices_adjusted
        WHERE symbol = 'KO' AND trade_date >= current_date - INTERVAL 20 DAY
        ORDER BY trade_date DESC
        LIMIT 10
        """,
        engine=db,
    )
    return


@app.cell
def _(db, mo):
    # Web: daily active users per app, last 14 days (gold table web.gold.daily_active).
    active = mo.sql(
        f"""
        SELECT activity_date, app, users, sessions, events
        FROM web.gold.daily_active
        WHERE activity_date >= current_date - INTERVAL 14 DAY
        ORDER BY activity_date DESC, app
        """,
        engine=db,
    )
    return


@app.cell
def _(db, mo):
    # Cross-catalog join: web activity next to the market calendar and SPY's close, one connection, two catalogs.
    joined = mo.sql(
        f"""
        SELECT a.activity_date, sum(a.users) AS users, s.trade_date IS NOT NULL AS trading_day, p.close AS spy_close
        FROM web.gold.daily_active a
        LEFT JOIN lake.sessions s ON s.trade_date = a.activity_date
        LEFT JOIN lake.prices_adjusted p ON p.symbol = 'SPY' AND p.trade_date = a.activity_date
        WHERE a.activity_date >= current_date - INTERVAL 30 DAY
        GROUP BY ALL
        ORDER BY a.activity_date DESC
        """,
        engine=db,
    )
    return


@app.cell
def _(db, mo):
    # Time travel: the lake as of an earlier snapshot. Maintenance keeps 72 h of snapshots; pick the newest one at
    # least a day old (else the one before the newest) and compare KO's row count then and now.
    snap = db.execute(
        """
        SELECT coalesce(max(snapshot_id) FILTER (WHERE snapshot_time < now() - INTERVAL 1 DAY), max(snapshot_id) - 1)
        FROM ducklake_snapshots('lake')
        """
    ).fetchall()[0][0]
    then_vs_now = mo.sql(
        f"""
        SELECT {snap} AS snapshot_id,
               (SELECT count(*) FROM lake.prices AT (VERSION => {snap}) WHERE symbol = 'KO') AS ko_rows_then,
               (SELECT count(*) FROM lake.prices WHERE symbol = 'KO') AS ko_rows_now
        """,
        engine=db,
    )
    return


if __name__ == "__main__":
    app.run()
