"""Lineage and checks in Dagster: Step.writes -> AssetMaterialization after exit 0, the writes maps against the stage
handlers' tables, the external asset specs, and read-only check evaluation on a local SQLite domain.
Skipped where dagster isn't installed (the host venv)."""
import pytest

dg = pytest.importorskip('dagster')

from lake_dagster import assets  # noqa: E402
from lake_dagster.plan import Drain, Mark, Parallel, Plan, Step, build_job  # noqa: E402
from lakekit.testing import local_lake, make_domain  # noqa: E402


def _keys(result):
    return [e.asset_key.to_user_string() for e in result.get_asset_materialization_events()]


# -- writes -> materializations -----------------------------------------------------------------------------------

def test_materialization_only_after_exit_zero():
    codes = {'ok': 0, 'soft fail': 1}
    plan = Plan('demo', 'demo', None, domain='markets', items=(
        Mark('hello'),
        Step('ok', 'x', writes=('prices', 'corporate_events')),
        Step('soft fail', 'x', writes=('option_bars',)),
        Step('no writes', 'x'),
    ))
    job = build_job(plan, lambda context, p, item: None if isinstance(item, Mark) else codes.get(item.name, 0))
    r = job.execute_in_process(instance=dg.DagsterInstance.ephemeral())
    assert r.success
    assert _keys(r) == ['markets/bronze/prices', 'markets/gold/corporate_events']


def test_no_domain_no_materializations_and_bad_table_fails_at_build():
    plan = Plan('demo2', 'demo2', None, items=(Step('ok', 'x', writes=('prices',)),))
    assert _keys(build_job(plan, lambda *a: 0).execute_in_process(instance=dg.DagsterInstance.ephemeral())) == []
    with pytest.raises(ValueError, match='no_such_table'):
        build_job(Plan('demo3', 'demo3', None, domain='markets', items=(Step('s', 'x', writes=('no_such_table',)),)),
                  lambda *a: 0)


def test_markets_writes_match_stage_handlers():
    from stock_lake.core.lake import TABLES
    from stock_lake.ingest.pipeline import STAGE_IDS, expand_stages
    from stock_lake.orchestration import markets as m
    assert set(m.STAGE_TABLES) <= set(STAGE_IDS)
    assert {t for ts in m.STAGE_TABLES.values() for t in ts} <= set(TABLES)
    assert set(m.DERIVE_WRITES) <= set(TABLES)
    for plan in m.PLANS.values():
        assert plan.domain == 'markets'
        items = [i for x in plan.items for i in (x.items if isinstance(x, Parallel) else (x,))]
        for item in items:
            cmd = getattr(item, 'cmd', '')
            if isinstance(item, Drain) or ' worker ' in f' {cmd} ':
                stages = item.stages if isinstance(item, Drain) else cmd.split('--stages ')[1].split()[0]
                allowed = m.writes(*(s for s in expand_stages(stages) if s in m.STAGE_TABLES))
                assert item.writes and set(item.writes) <= set(allowed), (plan.job, item.name)
            elif cmd.startswith('pipeline.py seed') or 'check_data' in cmd:
                assert not item.writes, (plan.job, item.name)


def test_web_ops_report_their_tables(monkeypatch):
    from web_lake import orchestration as web
    monkeypatch.setattr(web, 'run_step', lambda *a, **kw: 0)
    r = web.load_web_events.execute_in_process(instance=dg.DagsterInstance.ephemeral())
    assert sorted(_keys(r)) == ['web/bronze/events', 'web/gold/daily_active', 'web/gold/sessions']


# -- asset specs ----------------------------------------------------------------------------------------------------

def test_asset_specs_cover_every_table_and_view():
    from stock_lake.domain import MARKETS
    from stock_lake.orchestration import markets as m
    keys = {s.key.to_user_string(): s for s in m.ASSETS}
    assert len(keys) == len(m.ASSETS) == len(assets.asset_names(MARKETS))
    assert 'markets/bronze/prices' in keys and 'markets/silver/prices' in keys
    assert 'markets/gold/option_greeks_daily' in keys and 'markets/silver/events_alpaca' in keys
    assert not any(k.endswith('/lake_releases') for k in keys)
    deps = {d.asset_key.to_user_string() for d in keys['markets/gold/prices_adjusted'].deps}
    assert {'markets/silver/prices', 'markets/gold/corporate_events'} <= deps
    assert keys['markets/bronze/prices'].group_name == 'bronze' and keys['markets/bronze/prices'].description


# -- checks ---------------------------------------------------------------------------------------------------------

def test_contract_checks_map_to_tables():
    from stock_lake.core import contracts
    from stock_lake.orchestration import markets as m
    checks = m.contract_checks()
    fresh = [c for c in checks if c.dagster_name == 'fresh']
    assert {c.table for c in fresh} == set(contracts.FRESHNESS) and all(c.severity == 'error' for c in fresh)
    lake = [c for c in checks if c.name in {n for n, _, _ in contracts.LAKE_CHECKS}]
    assert len(lake) == len(contracts.LAKE_CHECKS)  # every LAKE_CHECK names its table before ':'
    assert len({(c.table, c.dagster_name) for c in checks}) == len(checks)


def test_checks_run_read_only_on_a_local_domain(tmp_path):
    import duckdb
    from lakekit import reader
    d = make_domain('tiny', tables={'events': ('n', 'n INTEGER, path VARCHAR')})
    with local_lake(tmp_path / 'lake', d) as lk:
        lk.load('events', [(1, 'a'), (2, 'a'), (3, 'b2')])
    checks = [
        assets.Check('events: has rows', 'error', 'SELECT * FROM tiny.events WHERE false', 'events', 'empty_ok'),
        assets.Check('events: duplicate path', 'warn', 'SELECT path FROM tiny.events GROUP BY 1 HAVING count(*) > 1',
                     'events', 'dup'),
        assets.Check('events: path b2', 'error', "SELECT * FROM tiny.events WHERE path = 'b2'", 'events', 'b2'),
        assets.Check('events: missing column', 'error', 'SELECT nope FROM tiny.events', 'events', 'missing'),
    ]
    opened = []

    def open_db(dom):
        db = reader.open([dom], roots={dom.name: tmp_path / 'lake'}, sandbox=False)
        opened.append(db)
        return db

    chk, job = assets.check_job(d, lambda: checks, 'tiny_asset_checks', open_db=open_db)
    defs = dg.Definitions(assets=assets.asset_specs(d), asset_checks=[chk], jobs=[job])
    with dg.instance_for_test() as inst:
        r = defs.resolve_job_def('tiny_asset_checks').execute_in_process(instance=inst)
    evals = {e.event_specific_data.check_name: e.event_specific_data
             for e in r.all_events if e.event_type_value == 'ASSET_CHECK_EVALUATION'}
    assert evals['empty_ok'].passed and evals['missing'].passed  # missing column: skipped, as check_data.py
    assert not evals['dup'].passed and evals['dup'].severity == dg.AssetCheckSeverity.WARN
    assert not evals['b2'].passed and evals['b2'].severity == dg.AssetCheckSeverity.ERROR
    assert evals['dup'].metadata['rows'].value == 1
    assert evals['b2'].asset_key == dg.AssetKey(['tiny', 'bronze', 'events'])
    with pytest.raises(duckdb.Error):  # the connection was read-only and is closed
        opened[0].execute('SELECT 1')
