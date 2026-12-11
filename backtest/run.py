"""Run one backtest over the exported catalog and write results/<strategy>-<ts>/.

    python run.py equity  [--start YYYY-MM-DD] [--end YYYY-MM-DD]
    python run.py options [--start YYYY-MM-DD] [--end YYYY-MM-DD]

Each strategy module exposes build(engine, catalog, signals, start, end), which adds its
venue, instruments, bars and strategy. This harness adds an equity recorder, runs the
engine and writes the reports.

The recorder exists because the Nautilus analyzer computes returns from the account
*balance*. For a cash account that drops when shares are bought, and for a margin account
it ignores open-position PnL. The recorder marks the book to the last bar close once a
day instead. CAGR, drawdown and Sharpe in summary.md come from that curve.
"""
from __future__ import annotations

import argparse
import importlib
import json
import math
import sys
import warnings
from datetime import timedelta
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig  # noqa: E402
from nautilus_trader.common.actor import Actor  # noqa: E402
from nautilus_trader.config import ActorConfig, LoggingConfig  # noqa: E402
from nautilus_trader.model.currencies import USD  # noqa: E402
from nautilus_trader.model.enums import PriceType  # noqa: E402
from nautilus_trader.model.identifiers import InstrumentId, Venue  # noqa: E402
from nautilus_trader.model.instruments import OptionContract  # noqa: E402
from nautilus_trader.persistence.catalog import ParquetDataCatalog  # noqa: E402

STRATEGIES = {
    "equity": ("value_equity", "strategies.value_equity"),
    "options": ("short_put", "strategies.short_put"),
    "spy-put": ("spy_put", "strategies.spy_put"),   # export_spy_put.py -> catalog_spy/
}
CATALOGS = {"spy_put": "catalog_spy"}  # default: catalog/ (export.py)
VENUE = Venue("SIM")
MARK_AT = pd.Timedelta(hours=22, minutes=5)  # after the rebalance alerts (22:00/22:01 UTC)
# Raised inside BacktestEngine.run under pandas 3.1; not ours to fix.
warnings.filterwarnings("ignore", message="Timestamp.utcnow is deprecated")


class EquityRecorderConfig(ActorConfig, frozen=True):
    first_mark_ns: int = 0


class EquityRecorder(Actor):
    """Once a day after the close: equity = cash balance + open positions at last close."""

    def __init__(self, config: EquityRecorderConfig):
        super().__init__(config)
        self.curve: list[tuple[pd.Timestamp, float]] = []

    def on_start(self) -> None:
        # A timer's first event fires one interval after start_time.
        start = pd.Timestamp(self.config.first_mark_ns, unit="ns", tz="UTC") - pd.Timedelta(days=1)
        self.clock.set_timer("equity-mark", timedelta(days=1), start_time=start, callback=self._mark)

    def _mark(self, event) -> None:
        account = self.portfolio.account(VENUE)
        if account is None:
            return
        equity = account.balance_total(USD).as_double()
        for pos in self.cache.positions_open(venue=VENUE):
            instrument = self.cache.instrument(pos.instrument_id)
            px = self.cache.price(pos.instrument_id, PriceType.LAST)
            px = pos.avg_px_open if px is None else px.as_double()
            mult = float(instrument.multiplier)
            # Options: Nautilus books the premium into the balance at the fill (even on a margin account),
            # so the position counts at market value, like a cash account; otherwise the open premium counts twice.
            if account.is_cash_account or isinstance(instrument, OptionContract):
                equity += float(pos.signed_qty) * px * mult
            else:  # margin: balance already holds realized PnL; add the unrealized part
                equity += float(pos.signed_qty) * (px - pos.avg_px_open) * mult
        day = pd.Timestamp(event.ts_event, unit="ns", tz="UTC").normalize().tz_localize(None)
        self.curve.append((day, equity))


def default_range(signals: pd.DataFrame) -> tuple[pd.Timestamp, pd.Timestamp]:
    start = pd.Timestamp(signals["trade_date"].min())
    # Hold the last rebalance for a month (or until the last exit), not zero days.
    end = pd.Timestamp(signals["trade_date"].max()) + pd.Timedelta(days=31)
    if "exit_date" in signals:
        end = max(end, pd.Timestamp(signals["exit_date"].max()))
    yesterday = pd.Timestamp.now(tz="UTC").normalize().tz_localize(None) - pd.Timedelta(days=1)
    return start, min(end, yesterday)


def spy_curve(first: pd.Timestamp, last: pd.Timestamp) -> pd.Series:
    import lakeread

    con = lakeread.connect()
    df = con.execute(
        """SELECT trade_date, close_tr FROM lake.prices_adjusted
           WHERE symbol = 'SPY' AND trade_date BETWEEN ? AND ? AND close_tr IS NOT NULL
           ORDER BY trade_date""",
        [first.date(), last.date()],
    ).df()
    con.close()
    return pd.Series(df["close_tr"].values, index=pd.to_datetime(df["trade_date"]), dtype=float)


def max_drawdown(curve: pd.Series) -> float:
    return float((curve / curve.cummax() - 1.0).min()) if len(curve) else float("nan")


def fills_notional(engine: BacktestEngine, fills: pd.DataFrame) -> float:
    if fills.empty:
        return 0.0
    mults: dict[str, float] = {}
    total = 0.0
    for iid, px, qty in zip(fills["instrument_id"], fills["last_px"], fills["last_qty"]):
        if iid not in mults:
            inst = engine.cache.instrument(InstrumentId.from_str(str(iid)))
            mults[iid] = float(inst.multiplier) if inst is not None else 1.0
        total += abs(float(px) * float(qty)) * mults[iid]
    return total


def jsonable(obj):
    if isinstance(obj, dict):
        return {str(k): jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [jsonable(v) for v in obj]
    if isinstance(obj, float) and not math.isfinite(obj):
        return None
    if isinstance(obj, (int, float, str, bool)) or obj is None:
        return obj
    return str(obj)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("strategy", choices=sorted(STRATEGIES))
    ap.add_argument("--start", help="first date, YYYY-MM-DD (default: first signal trade_date)")
    ap.add_argument("--end", help="last date, YYYY-MM-DD (default: last trade_date + 31 days, or last exit_date)")
    args = ap.parse_args()

    name, module_name = STRATEGIES[args.strategy]
    signals_path = HERE / "signals" / f"{name}.parquet"
    if not signals_path.exists():
        raise SystemExit(f"missing {signals_path}; run export.py first")
    signals = pd.read_parquet(signals_path)
    d_start, d_end = default_range(signals)
    start = pd.Timestamp(args.start) if args.start else d_start
    end = pd.Timestamp(args.end) if args.end else d_end
    start_utc = start.normalize().tz_localize("UTC")
    end_utc = end.normalize().tz_localize("UTC") + pd.Timedelta(days=1) - pd.Timedelta(nanoseconds=1)
    print(f"{name}: {start.date()} -> {end.date()}  ({len(signals):,} signal rows)")

    engine = BacktestEngine(
        config=BacktestEngineConfig(
            trader_id="BACKTESTER-001",
            logging=LoggingConfig(log_level="ERROR"),
        )
    )
    catalog = ParquetDataCatalog(str(HERE / CATALOGS.get(name, "catalog")))
    module = importlib.import_module(module_name)
    module.build(engine, catalog, signals, start_utc, end_utc)

    recorder = EquityRecorder(EquityRecorderConfig(component_id="EquityRecorder", first_mark_ns=(start_utc + MARK_AT).value))
    engine.add_actor(recorder)

    engine.run(start=start_utc, end=end_utc)

    out = HERE / "results" / f"{name}-{pd.Timestamp.now():%Y%m%d-%H%M%S}"
    out.mkdir(parents=True, exist_ok=True)

    fills = engine.trader.generate_fills_report()
    positions = engine.trader.generate_positions_report()
    account = engine.trader.generate_account_report(VENUE)
    fills.to_csv(out / "fills.csv")
    positions.to_csv(out / "positions.csv")
    account.to_csv(out / "account.csv")

    # Equity curve on trading days only (SPY's sessions); the timer also fires on weekends.
    raw = pd.Series(dict(recorder.curve), dtype=float).sort_index()
    spy = spy_curve(raw.index.min(), raw.index.max()) if len(raw) else pd.Series(dtype=float)
    curve = raw[raw.index.isin(spy.index)] if len(spy) else raw
    curve.rename("equity").to_csv(out / "equity.csv", index_label="date")
    starting = float(engine.portfolio.account(VENUE).starting_balances()[USD].as_double())
    daily = pd.concat([pd.Series([starting]), curve.reset_index(drop=True)]).pct_change().dropna()
    daily.index = curve.index

    analyzer = engine.portfolio.analyzer
    try:
        curve_stats = analyzer._calculate_returns_stats(daily)  # same statistics, our returns
    except Exception as exc:  # private API; keep the run's other outputs if it changes
        curve_stats = {"error": repr(exc)}
    result = engine.get_result()
    stats = {
        "strategy": name,
        "start": str(start.date()),
        "end": str(end.date()),
        "returns_equity_curve": curve_stats,
        "pnls": result.stats_pnls,
        "general": analyzer.get_performance_stats_general(),
        "returns_nautilus_account_balance": result.stats_returns,
        "total_orders": result.total_orders,
        "total_positions": result.total_positions,
        "iterations": result.iterations,
    }
    (out / "stats.json").write_text(json.dumps(jsonable(stats), indent=2))

    # Headline numbers.
    final = float(curve.iloc[-1]) if len(curve) else starting
    days = (curve.index[-1] - curve.index[0]).days if len(curve) > 1 else 0
    years = max(days, 1) / 365.25
    total_ret = final / starting - 1.0
    cagr = (final / starting) ** (1.0 / years) - 1.0 if days > 0 else float("nan")
    mdd = max_drawdown(pd.concat([pd.Series([starting]), curve.reset_index(drop=True)]))
    sharpe = float(daily.mean() / daily.std() * math.sqrt(252)) if len(daily) > 1 and daily.std() > 0 else float("nan")
    traded = fills_notional(engine, fills)
    avg_equity = float(curve.mean()) if len(curve) else starting
    turnover = traded / avg_equity
    spy_ret = float(spy.iloc[-1] / spy.iloc[0] - 1.0) if len(spy) > 1 else float("nan")
    spy_cagr = (1.0 + spy_ret) ** (1.0 / years) - 1.0 if days > 0 and len(spy) > 1 else float("nan")
    spy_mdd = max_drawdown(spy)
    extra = getattr(module, "summary_notes", None)
    strategies = engine.trader.strategies()
    skipped = sum(len(getattr(s, "skipped", [])) for s in strategies)

    rng = f"{curve.index[0].date()} -> {curve.index[-1].date()}" if len(curve) else "n/a"
    lines = [
        f"# {name} backtest",
        "",
        f"- Range: {rng} ({len(curve)} sessions); requested {start.date()} -> {end.date()}",
        f"- Starting equity: {starting:,.0f} USD; final equity: {final:,.0f} USD",
        "",
        "| metric | strategy | SPY (close_tr) |",
        "|---|---:|---:|",
        f"| Total return | {total_ret:.2%} | {spy_ret:.2%} |",
        f"| CAGR | {cagr:.2%} | {spy_cagr:.2%} |",
        f"| Max drawdown | {mdd:.2%} | {spy_mdd:.2%} |",
        f"| Sharpe (daily, rf=0, x sqrt 252) | {sharpe:.2f} | {_sharpe(spy):.2f} |",
        "",
        f"- Fills: {len(fills)}; orders: {result.total_orders}; positions: {result.total_positions}",
        f"- Traded notional: {traded:,.0f} USD; turnover: {turnover:.2f}x average equity "
        f"({turnover / years:.2f}x per year)",
        f"- Commissions: {_commissions(fills):,.2f} USD",
        f"- Skipped or capped orders: {skipped} (see the strategy's `skipped` list)",
        "",
        "Equity is marked daily at the last bar close (`equity.csv`). `stats.json` holds the "
        "Nautilus statistics on that curve (`returns_equity_curve`) and on the account balance "
        "(`returns_nautilus_account_balance`, which ignores open positions). Its `pnls` are "
        "Nautilus's realized position PnLs; for a cash account the total counts cash spent on "
        "shares still held as a loss, so use the equity curve for performance.",
    ]
    if callable(extra):
        lines += ["", *extra(engine)]
    (out / "summary.md").write_text("\n".join(lines) + "\n")

    print(f"results: {out}")
    print(f"  total return {total_ret:.2%} (SPY {spy_ret:.2%}), CAGR {cagr:.2%}, max DD {mdd:.2%}, "
          f"Sharpe {sharpe:.2f}, fills {len(fills)}, turnover {turnover:.2f}x, skipped {skipped}")
    engine.dispose()


def _sharpe(prices: pd.Series) -> float:
    r = prices.pct_change().dropna()
    return float(r.mean() / r.std() * math.sqrt(252)) if len(r) > 1 and r.std() > 0 else float("nan")


def _commissions(fills: pd.DataFrame) -> float:
    if fills.empty or "commission" not in fills:
        return 0.0
    return float(sum(float(str(c).split()[0]) for c in fills["commission"]))


if __name__ == "__main__":
    main()
