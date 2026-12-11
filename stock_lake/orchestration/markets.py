"""Dagster code location `markets`: `dagster api grpc -m stock_lake.orchestration.markets` (port 4000).

The cron scripts as jobs, one op per script step, same order, same command lines, same hard/soft rules:
    morning              scripts/morning.sh            weekdays 09:05 ET   max 90 min
    option_snapshots     scripts/option_snapshots.sh   weekdays 15:30 ET
    nightly_minute_bars  scripts/nightly.sh            weekdays 21:05 ET
    weekly               scripts/weekly.sh             Saturday 06:05 ET   max 48 h
    backfill             scripts/backfill.py's seeds + per-pool workers, manual, run config
    markets_asset_checks read-only contract checks on the assets   weekdays 09:50 + 22:15 ET   (new, STOPPED)
Run containers mount data/ and .env at /app (the repo layout), so the scripts' relative command lines work as is.
Dates are computed in ET when the op runs, as `date` did when the script line ran. There is no ET-hour gate: the
schedules (execution_timezone America/New_York) fire at the right hour, and keep the scripts' weekday rules.

Each step appends its output and the `== <ts> <step> exit N` markers to data/logs/<log>.log (the cron log names:
morning, option_snapshots, nightly, weekly), plus each script's header and end markers (`morning refresh`,
`check_data --quick exit N`, `nightly done`, ...), so duckpond's cron card and status.py read Dagster runs the same
way. A hard step (no `|| ...` in the script) fails the run; a soft step logs its exit and the run goes on.

All schedules start STOPPED: the cutover enables them one at a time (`dagster schedule start <name>`). Every job
carries a `lake/job` tag (dagster.yaml allows one run per value). Ops that write gold (derive, build_gold,
build_iv_daily) use pool `gold_writer`.

Catalog: every markets table and view is an external asset ([markets, layer, table], lake_dagster.assets). A step
with `writes` logs an AssetMaterialization per table after its command exits 0 (STAGE_TABLES: what each stage's
handler loads); markets_asset_checks evaluates contracts' freshness and cross-table checks on them, read-only.
"""
import os
import shlex
import time
from collections.abc import Callable, Iterable
from datetime import date, datetime, timedelta
from typing import Any

import dagster as dg

from lake_dagster import plan as kit
from lake_dagster.jobs import Pools, command_job, et_schedule
from lake_dagster.plan import PY, Drain, Mark, Parallel, Plan, Step, op_name  # noqa: F401  (re-exported)
from lake_dagster.steps import ET, ROOT, data_dir, mark, run_step  # noqa: F401

GOLD = Pools.GOLD
DRAIN_SLEEP_SECONDS = kit.DRAIN_SLEEP_SECONDS
SYMS_DEFAULT = 'AAPL,MSFT,KO,NVDA,AMZN,GOOGL,META,TSLA'  # scripts/option_snapshots.sh
CHAIN_SYMS_DEFAULT = 'SPY,SPX,SPXW'  # scripts/option_snapshots.sh CHAIN_SYMS: every 0-60 DTE expiry, 75-105% strikes
sleep = time.sleep  # patched in tests


# -- lineage: the markets tables each stage handler / gold command loads (Step.writes -> AssetMaterialization) -------

# Stage -> tables its handler loads (lake.load / bulk Loader targets in stock_lake/ingest/sources/*.py and bulk.py).
# tests/orchestration/test_lineage.py checks every stage exists in pipeline and every table in lake.TABLES.
STAGE_TABLES = {
    'identities': ('securities', 'security_identity', 'security_identifier_history'),
    'asset_lookup': ('securities',),
    'actions': ('actions', 'dividend_events'),
    'prices': ('prices',),
    'option_bars': ('option_bars',),
    'option_snapshots': ('option_contract_observations', 'options_eod'),
    'option_contracts': ('option_contract_observations',),
    'calendar': ('trading_calendar',),
    'news': ('news',),
    'option_bars_1m': ('option_bars_1m',),
    'stock_bars_1m': ('stock_bars_1m',),
    'sec_tickers': ('issuer_ticker_map',),
    'sec_filings': ('sec_filings', 'sec_filing_items'),
    'sec_financials': ('financial_facts',),
    'insider_filings': ('insider_transactions', 'insider_owners'),
    'sec_bulk_financials': ('financial_facts',),
    'sec_bulk_filings': ('sec_filings', 'sec_filing_items'),
    'sec_entities': ('sec_entities',),
    'insider_bulk': ('insider_transactions', 'insider_owners'),
    'treasury': ('treasury_yields',),
    'profiles': ('profiles',),
    'dividends': ('yahoo_actions', 'dividends'),
    'earnings': ('earnings_events',),
    'analysts': ('analyst_rating_changes', 'analyst_consensus', 'top_holders', 'holder_breakdown'),
    'index_prices': ('index_prices',),
    'fund_profiles': ('fund_profiles',),
    'sp500': ('sp500_constituents', 'sp500_changes'),
    'cboe_options': ('cboe_options_daily',),
    'cboe_pc_archive': ('cboe_options_daily',),
    'ff_factors': ('factor_returns',),
}

# scripts/derive.py without --only (its docstring, in run order): every table it rebuilds or updates.
DERIVE_WRITES = ('issuer_links', 'cik_lineage', 'silver.events_alpaca', 'silver.events_yfinance', 'event_overrides',
                 'corporate_events', 'split_history', 'option_split_successors', 'eps_quarterly', 'shares_outstanding',
                 'insider_activity', 'analyst_actions', 'news_mentions_daily', 'market_breadth_daily', 'spy_skew_daily',
                 'implied_correlation_daily', 'option_volume_daily', 'option_intraday_daily', 'stock_bars_1h',
                 'sp500_membership', 'data_issues', 'quarantine_summary')
MINUTE_GOLD = ('option_intraday_daily', 'stock_bars_1h')


def writes(*stages: str):
    """The tables the given stages' handlers load, first occurrence order."""
    out = []
    for s in stages:
        out += [t for t in STAGE_TABLES[s] if t not in out]
    return tuple(out)


# -- plan: what each job runs, in order (Step/Mark/Drain/Parallel/Plan: lake_dagster.plan) ----------------------------

def _seed(stage: str, args: str = '', soft: bool = True):
    return Step(f'seed {stage}', f'pipeline.py seed {stage}{" " + args if args else ""}', soft)


MORNING = Plan('morning', 'morning', '5 9 * * 1-5', max_runtime=90 * 60, description='scripts/morning.sh',
               domain='markets', items=(
    Mark('morning refresh'),
    # open interest: Alpaca keeps no history, a missed day is lost. The only hard steps.
    _seed('option_contracts', soft=False),
    _seed('calendar', soft=False),
    Step('open interest worker', 'pipeline.py worker --stages option_contracts,calendar --max-jobs 0', soft=False,
         writes=writes('option_contracts', 'calendar')),
    # Cboe market statistics (volume, open interest, put/call per product) for the sessions not covered yet
    _seed('cboe_options', '--start {d10}'),
    Step('cboe_options worker', 'pipeline.py worker --stages cboe_options --max-jobs 0', writes=writes('cboe_options')),
    _seed('treasury', '--start {d30}'),
    _seed('actions', '--start {d30}'),
    Step('treasury/actions worker', 'pipeline.py worker --stages treasury,actions --max-jobs 0',
         writes=writes('treasury', 'actions')),
    _seed('prices', '--from-lake --limit 100000 --batch 100 --start {d10}'),
    _seed('option_bars', '--from-lake --limit 10000000 --batch 10000 --start {d10}'),
    Step('daily bars worker', 'pipeline.py worker --stages prices,option_bars --threads 4 --max-jobs 0',
         writes=writes('prices', 'option_bars')),
    _seed('news', '--start {d7}'),
    Step('news worker', 'pipeline.py worker --stages news --max-jobs 0', writes=writes('news')),
    _seed('index_prices'),
    Step('index_prices worker', 'pipeline.py worker --stages index_prices --max-jobs 0', writes=writes('index_prices')),
    Step('load_macro_events', 'scripts/load_macro_events.py', writes=('macro_events',)),
    Step('derive', 'scripts/derive.py', pool=GOLD, writes=DERIVE_WRITES),
    Step('build_iv_daily', 'scripts/build_iv_daily.py --days 5', pool=GOLD, writes=('iv_daily',)),
    Step('build_gold', 'scripts/build_gold.py --tables implied_correlation_daily', pool=GOLD,
         writes=('implied_correlation_daily',)),
    Step('build_gold option_greeks_daily', 'scripts/build_gold.py --tables option_greeks_daily', pool=GOLD,
         writes=('option_greeks_daily',)),
    Step('build_gold holdings_option_candidates', 'scripts/build_gold.py --tables holdings_option_candidates',
         pool=GOLD, writes=('holdings_option_candidates',)),
    Step('check_data --quick', 'scripts/check_data.py --quick'),  # its exit line is morning's end marker
))

OPTION_SNAPSHOTS = Plan('option_snapshots', 'option_snapshots', '30 15 * * 1-5', max_runtime=2 * 3600,
                        description='scripts/option_snapshots.sh (SYMS: env, or run tag lake/syms)',
                        domain='markets', items=(
    Mark('snapshots for {syms} exp {exp}; chains {chain_syms} 0-60 DTE'),
    _seed('prices', '--symbols {syms} --start {d10}', soft=False),
    _seed('option_snapshots', '--symbols {syms} --expiration {exp}', soft=False),
    # soft: a failed chain seed must not cost the stock snapshots
    Step('seed option_snapshots chains',
         'pipeline.py seed option_snapshots --symbols {chain_syms} --dte 0-60 --strike-range 0.75,1.05'),
    Step('snapshot worker', 'pipeline.py worker --stages prices,option_snapshots --max-jobs 0', soft=False,
         writes=writes('prices', 'option_snapshots')),
))

NIGHTLY = Plan('nightly_minute_bars', 'nightly', '5 21 * * 1-5', max_runtime=14 * 3600,
               description='scripts/nightly.sh: the worker exits at the 08:50 ET blackout or on data/stop_minute_bars',
               domain='markets', items=(
    Mark('nightly minute bars'),
    Step('seed_minute_bars', 'scripts/seed_minute_bars.py --stage both --start {month1}'),
    Step('minute bars worker', 'pipeline.py worker --stages option_bars_1m,stock_bars_1m --threads 10 --max-jobs 0',
         writes=writes('option_bars_1m', 'stock_bars_1m')),
    Step('minute gold', 'scripts/derive.py --only option_intraday_daily,stock_bars_1h', pool=GOLD, writes=MINUTE_GOLD),
    Mark('nightly done'),
))

WEEKLY_SEC = ('sec_bulk_financials', 'sec_bulk_filings', 'sec_entities', 'insider_bulk')
WEEKLY_YAHOO = ('profiles', 'earnings', 'dividends', 'analysts', 'fund_profiles')

WEEKLY = Plan('weekly', 'weekly', '5 6 * * 6', max_runtime=48 * 3600, stop_marker='weekly run stopped',
              description='scripts/weekly.sh', domain='markets', items=(
    Mark('weekly refresh'),
    _seed('identities'),
    _seed('sec_tickers'),
    Step('universe worker', 'pipeline.py worker --stages identities,sec_tickers --max-jobs 0',
         writes=writes('identities', 'sec_tickers')),
    _seed('sp500'),
    Step('sp500 worker', 'pipeline.py worker --stages sp500 --max-jobs 0', writes=writes('sp500')),
    _seed('ff_factors'),
    Step('ff_factors worker', 'pipeline.py worker --stages ff_factors --max-jobs 0', writes=writes('ff_factors')),
    *(_seed(s, '--as-of {today}') for s in ('sec_bulk_financials', 'sec_bulk_filings', 'sec_entities')),
    _seed('insider_bulk', '--start {last_jan1}'),
    *(_seed(s, '--from-lake --limit 100000 --batch 50')
      for s in ('asset_lookup', 'profiles', 'earnings', 'dividends', 'analysts', 'fund_profiles')),
    _seed('news', '--start {d30}'),
    Mark('workers'),
    # writes: only the stages weekly seeds for each drain (a worker also runs any other queued job of its sources)
    Parallel((Drain('asset_lookup,news', writes=writes('asset_lookup', 'news')),
              Drain('sec,yfinance', writes=writes(*WEEKLY_SEC, *WEEKLY_YAHOO)),
              Drain('yfinance', writes=writes(*WEEKLY_YAHOO)))),
    Mark('workers done'),
    Step('prune SEC cache',
         '-c \'import sys; sys.path.insert(0, "scripts"); import backfill; backfill.prune_bulk_cache()\''),
    Step('derive', 'scripts/derive.py', pool=GOLD, writes=DERIVE_WRITES),
    Step('check_data --quick', 'scripts/check_data.py --quick'),
))

PLANS = {p.job: p for p in (MORNING, OPTION_SNAPSHOTS, NIGHTLY, WEEKLY)}


def dates(now: datetime | None = None, syms: str | None = None):
    """The scripts' `date` arithmetic, in ET: today, today-7/10/30 days, first of last month, Jan 1 of last year,
    next Friday's expiration (a week out on a Friday), and the snapshot symbols and chain underlyings."""
    now = now.astimezone(ET) if now else datetime.now(ET)
    t = now.date()
    first = t.replace(day=1)
    return {
        'today': t.isoformat(),
        'd7': (t - timedelta(days=7)).isoformat(),
        'd10': (t - timedelta(days=10)).isoformat(),
        'd30': (t - timedelta(days=30)).isoformat(),
        'month1': (first - timedelta(days=1)).replace(day=1).isoformat(),
        'last_jan1': date(t.year - 1, 1, 1).isoformat(),
        'exp': (t + timedelta(days=(4 - t.weekday()) % 7 or 7)).isoformat(),
        'syms': syms or os.getenv('SYMS') or SYMS_DEFAULT,
        'chain_syms': os.getenv('CHAIN_SYMS') or CHAIN_SYMS_DEFAULT,
    }


def commands(plan: Plan, now: datetime | None = None, syms: str | None = None):
    """The plan's command lines in run order (shlex-joined); a Parallel group is a sorted list. For tests and the
    drift check against the scripts."""
    d = dates(now, syms)

    def one(item: Step | Drain):
        return shlex.join(item.argv(d))

    out = []
    for item in plan.items:
        if isinstance(item, Parallel):
            out.append(sorted(one(i) for i in item.items))
        elif not isinstance(item, Mark):
            out.append(one(item))
    return out


# -- queue reads ------------------------------------------------------------------------------------------------------

def unfinished(stages: str | Iterable[str]):
    """weekly.sh's unfinished(): jobs of these stages or sources (text 'sec,yfinance' or a list of stages) still to
    run (pending, retry or running), from data/jobs.sqlite read-only. 0 if the queue can't be read, as the script's
    `|| echo 0`."""
    import sqlite3
    try:
        if isinstance(stages, str):
            from stock_lake.ingest.pipeline import expand_stages
            stages = expand_stages(stages)
        stages = list(stages)
        if not stages:
            return 0
        db = sqlite3.connect(f'file:{data_dir()}/jobs.sqlite?mode=ro', uri=True, timeout=30)
        try:
            return db.execute(f"SELECT count(*) FROM jobs WHERE status IN ('pending', 'retry', 'running') "
                              f"AND stage IN ({','.join('?' * len(stages))})", stages).fetchone()[0]
        finally:
            db.close()
    except Exception:
        return 0


def drain(context: dg.OpExecutionContext, name: str, argv: list[str], left: Callable[[], int], log_job: str,
          env: dict[str, str] | None = None):
    """lake_dagster.plan.drain with this module's run_step and sleep (looked up per call: tests patch them)."""
    return kit.drain(context, name, argv, left, log_job, env, run=run_step, sleep=sleep)


# -- jobs -------------------------------------------------------------------------------------------------------------

def run_item(context: dg.OpExecutionContext, plan: Plan, item: Step | Mark | Drain):
    """Run one plan item: dates computed now, in ET (as the script line's `date`). Returns the step's exit code
    (a Drain: its last worker run's), None for a Mark."""
    syms = context.run.tags.get('lake/syms') if getattr(context, 'run', None) else None
    d = dates(syms=syms)
    try:
        if isinstance(item, Mark):
            mark(context, item.text.format(**d), log_job=plan.log)
            return None
        if isinstance(item, Drain):
            return drain(context, item.name, item.argv(), lambda: unfinished(item.stages), plan.log)
        return run_step(context, item.name, item.argv(d), soft=item.soft, log_job=plan.log)
    except (dg.DagsterExecutionInterruptedError, KeyboardInterrupt):
        if plan.stop_marker:
            mark(context, plan.stop_marker, log_job=plan.log)
        raise


def build_job(plan: Plan):
    """The plan as a Dagster job (lake_dagster.plan.build_job), each op running run_item."""
    return kit.build_job(plan, lambda context, plan_, item: run_item(context, plan_, item))


JOBS = {name: build_job(p) for name, p in PLANS.items()}
morning, option_snapshots, nightly_minute_bars, weekly = (JOBS[n] for n in PLANS)

SCHEDULES = [et_schedule(JOBS[p.job], p.cron, skip_if_active=False) for p in PLANS.values() if p.cron]


# -- backfill: backfill.py's seeds and worker pools, without its maintenance loop (platform schedules that) ---------

def parse_workers(text: str):
    """'alpaca=3,sec=1,yfinance=4' -> [('alpaca_1', 'alpaca'), ...] over backfill.POOLS (pool -> --stages)."""
    from stock_lake.ops.backfill import POOLS
    out = []
    for part in filter(None, (p.strip() for p in text.split(','))):
        src, _, n = part.partition('=')
        if src not in POOLS or not n.isdigit():
            raise dg.Failure(f'bad workers entry {part!r}: want <pool>=<count>, pools {", ".join(POOLS)}')
        out += [(f'{src}_{i}', src) for i in range(1, int(n) + 1)]
    if not out:
        raise dg.Failure('no workers')
    return out


def backfill_stages(pool: str):
    """The backfill stages a pool's worker serves: the drain condition (backfill.py's jobs_left, per pool)."""
    from stock_lake.ingest.pipeline import expand_stages
    from stock_lake.ops.backfill import POOLS, STAGES
    return [s for s in expand_stages(POOLS[pool]) if s in STAGES]


@dg.op(out=dg.DynamicOut(dict), config_schema={
    'workers': dg.Field(str, default_value='alpaca=3,sec=2,yfinance=1',
                        description='pool=count,... (pools alpaca, sec, yfinance; alpaca shares 200 req/min)'),
    'seed': dg.Field(bool, default_value=True, description="seed every stage first (backfill.py without --no-seed)"),
    'duckdb_memory_gb': dg.Field(float, default_value=16.0, description='total over all workers, split evenly'),
})
def backfill_plan(context: dg.OpExecutionContext):
    """Seed (universe first: the later seeds read it --from-lake), then one dynamic output per worker."""
    from stock_lake.ops.backfill import POOLS, SEEDS
    cfg = context.op_config
    workers = parse_workers(cfg['workers'])
    per_worker_mb = int(cfg['duckdb_memory_gb'] * 1024 / len(workers))
    context.log.info(f"DuckDB memory: {cfg['duckdb_memory_gb']:g}GB total = {per_worker_mb}MB x {len(workers)} workers")
    if cfg['seed']:
        seed = lambda s: run_step(context, f'seed {s[0]}', [PY, 'pipeline.py', 'seed', *s], soft=True,
                                  log_job='backfill')
        for s in SEEDS[:2]:
            seed(s)
        run_step(context, 'universe worker', [PY, 'pipeline.py', 'worker', '--stages', 'identities,sec_tickers',
                                              '--max-jobs', '0'], soft=True, log_job='backfill')
        for s in SEEDS[2:]:
            seed(s)
    for name, pool in workers:
        yield dg.DynamicOutput({'name': name, 'pool': pool, 'stages': POOLS[pool], 'memory_mb': per_worker_mb},
                               mapping_key=name)


@dg.op
def backfill_worker(context: dg.OpExecutionContext, spec: Any):
    """One worker (no --loop) over its pool, rerun while the pool's backfill stages have unfinished jobs, so the
    run ends when they are drained. Output in data/logs/worker-<pool>-<n>.log, as backfill.py."""
    stages = backfill_stages(spec['pool'])
    code = drain(context, f"worker {spec['stages']}",
                 [PY, 'pipeline.py', 'worker', '--stages', spec['stages'], '--max-jobs', '0'],
                 lambda: unfinished(stages), log_job=f"worker-{spec['name'].replace('_', '-')}",
                 env={'DUCKDB_MEMORY_LIMIT': f"{spec['memory_mb']}MB"})
    if code == 0:  # lineage: the pool's backfill stages are drained
        kit.report_writes(context, 'markets', writes(*(s for s in stages if s in STAGE_TABLES)), job='backfill',
                          step=f"worker {spec['name']}")


@dg.job(tags={'lake/job': 'backfill'}, description='scripts/backfill.py: seeds + per-pool workers until drained')
def backfill():
    backfill_plan().map(backfill_worker)


# -- hello (Phase 2 smoke test) ----------------------------------------------------------------------------------------

def _run_step(*a: Any, **kw: Any):
    return run_step(*a, **kw)  # this module's run_step at call time (tests patch it)


hello = command_job('hello', ['.venv/bin/python', '-c', "import lake, lakekit; print('ok')"], max_runtime=600,
                    run=_run_step)


# -- catalog: every markets table and view as an external asset, plus read-only contract checks -----------------------

def _load_env():
    """The run container's /app/.env (only that file, set variables win), as the classic commands' collectors do."""
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    load_dotenv(ROOT / '.env', override=False)


def contract_checks():
    """Checks of the markets_asset_checks job, from stock_lake.core.contracts (the SQL check_data.py --quick runs):
    FRESHNESS_CHECKS (error), LAKE_CHECKS (their severity) on the table named before ':', every silver view binds
    (error), no open error data_issues (error). MINUTE_CHECKS (sampled sessions) and the reject-rule scans stay in
    check_data.py. ~20 s against prod (2026-12-02)."""
    from lake_dagster.assets import Check, checks_for
    from stock_lake.core import contracts
    from stock_lake.domain import MARKETS
    out = checks_for(MARKETS, contracts.FRESHNESS_CHECKS, check_name=lambda name: 'fresh')
    out += checks_for(MARKETS, contracts.LAKE_CHECKS)
    out += [Check(f'{v}: view does not bind', 'error', f'SELECT * FROM lake.{v} LIMIT 0', v, 'binds')
            for v in MARKETS.views() if v.startswith('silver.')]
    out.append(Check('data_issues: open error issues', 'error',
                     "SELECT issue_id, issue_type, symbol, event_date, details FROM lake.data_issues "
                     "WHERE severity = 'error' AND status = 'open'", 'data_issues', 'no_open_errors'))
    return out


def _catalog():
    from lake_dagster.assets import asset_specs, check_job
    from stock_lake.domain import MARKETS
    checks, job = check_job(MARKETS, contract_checks, 'markets_asset_checks', max_runtime=30 * 60, load_env=_load_env,
                            description='Read-only freshness and contract checks (stock_lake.core.contracts) on the '
                                        'markets assets; never writes')
    return asset_specs(MARKETS), checks, job


ASSETS, ASSET_CHECKS, markets_asset_checks = _catalog()
CHECK_SCHEDULES = [  # after morning (09:05 ET, usually done by 09:45) and after the session turns final (20:15 ET)
    et_schedule(markets_asset_checks, '50 9 * * 1-5', name='markets_asset_checks_morning'),
    et_schedule(markets_asset_checks, '15 22 * * 1-5', name='markets_asset_checks_evening'),
]

defs = dg.Definitions(jobs=[hello, *JOBS.values(), backfill, markets_asset_checks],
                      schedules=SCHEDULES + CHECK_SCHEDULES, assets=ASSETS, asset_checks=[ASSET_CHECKS])
