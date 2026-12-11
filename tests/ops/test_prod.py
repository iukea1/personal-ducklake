"""Read-only checks against the shared prod lake: `pytest --prod` (skipped otherwise).

They assert invariants that must always hold in prod. Gold checks skip until scripts/derive.py has filled
corporate_events. prod_lake is attached READ_ONLY; nothing here can write.
"""
import pytest

pytestmark = pytest.mark.prod


def q(lk, sql, *args):
    return lk.db.execute(sql, list(args)).fetchall()


def gold_ready(lk):
    return q(lk, "SELECT count(*) FROM lake.corporate_events WHERE sources LIKE '%alpaca%'")[0][0] >= 1000


def test_every_view_binds(prod_lake):
    broken = []
    for schema, view in q(prod_lake, "SELECT schema_name, view_name FROM duckdb_views() WHERE database_name = 'lake'"):
        try:
            prod_lake.db.execute(f'SELECT * FROM lake.{schema}.{view} LIMIT 0')
        except Exception as exc:  # noqa: BLE001
            broken.append((schema, view, str(exc).splitlines()[0][:100]))
    assert not broken


def test_no_test_fixture_rows_in_prod(prod_lake):
    # 2026-11-08: a test fixture once wrote bars dated 2024-01..02 with retrieved_at 2026-11-07 00:00 UTC.
    assert q(prod_lake, "SELECT count(*) FROM lake.main.prices WHERE retrieved_at = TIMESTAMPTZ '2026-11-07 00:00:00+00' "
                        "AND symbol IN ('SPL','DIV','NOM','CRS','REV','FWD','MIS')")[0][0] == 0
    assert q(prod_lake, "SELECT count(*) FROM lake.silver.events_alpaca WHERE source_id IN ('a1','a2','a3','a4','a5')")[0][0] == 0


def test_known_splits_are_smooth(prod_lake):
    for sym, day in (('NVDA', '2024-06-10'), ('AAPL', '2020-08-31')):
        (prev, cur), = q(prod_lake, """SELECT lag(close_adj) OVER (ORDER BY trade_date), close_adj FROM lake.prices_adjusted
                                       WHERE symbol = ? AND trade_date BETWEEN ?::DATE - 7 AND ?::DATE
                                       QUALIFY trade_date = ?::DATE""", sym, day, day, day)
        assert abs(cur / prev - 1) < 0.10, (sym, prev, cur)


def test_split_history_is_populated(prod_lake):
    assert q(prod_lake, 'SELECT count(*) FROM lake.split_history')[0][0] > 5000


def test_silver_excludes_exactly_the_quarantined_prices(prod_lake):
    bronze, = q(prod_lake, "SELECT count(*) FROM lake.main.prices WHERE symbol = 'KO'")[0]
    silver, = q(prod_lake, "SELECT count(*) FROM lake.silver.prices WHERE symbol = 'KO'")[0]
    rejected, = q(prod_lake, "SELECT count(*) FROM lake.silver.quarantine WHERE table_name = 'prices' AND row_key LIKE 'KO|%'")[0]
    assert silver == bronze - rejected


def test_ko_dividends_present(prod_lake):
    assert q(prod_lake, "SELECT count(*) FROM lake.dividends_clean WHERE symbol = 'KO'")[0][0] >= 40


def test_gold_no_uncorroborated_inferred_splits(prod_lake):
    if not gold_ready(prod_lake):
        pytest.skip('gold not built yet (run scripts/derive.py)')
    # Crash-vs-split guard: an applied inferred split always records outside-price corroboration.
    bad = q(prod_lake, """SELECT symbol, ex_date FROM lake.corporate_events
                          WHERE confidence = 'inferred_high' AND status = 'applied'
                            AND coalesce(json_array_length(evidence::JSON->'corroborations'), 0)
                                < coalesce((evidence::JSON->>'required')::INT, 1)""")
    assert not bad


def test_gold_no_open_errors(prod_lake):
    if not gold_ready(prod_lake):
        pytest.skip('gold not built yet (run scripts/derive.py)')
    assert q(prod_lake, "SELECT count(*) FROM lake.data_issues WHERE severity = 'error' AND status = 'open'")[0][0] == 0


def test_gold_split_history_matches_corporate_events(prod_lake):
    if not gold_ready(prod_lake):
        pytest.skip('gold not built yet (run scripts/derive.py)')
    missing = q(prod_lake, """SELECT count(*) FROM lake.corporate_events c
                              WHERE c.status = 'applied' AND c.event_type IN ('split', 'reverse_split', 'stock_dividend')
                                AND NOT EXISTS (SELECT 1 FROM lake.split_history s
                                                WHERE s.symbol = c.symbol AND s.ex_date = c.ex_date)""")[0][0]
    assert missing == 0


def test_writable_attach_to_prod_is_refused(prod_lake):
    import lake
    with pytest.raises(RuntimeError, match='read-only'):
        lake.Lake(lake.Path('data/lake'))  # prod env is loaded here; only read_only=True is allowed
