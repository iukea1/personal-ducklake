"""The terminal-value lines of overrides/corporate_events.csv resolve into lake.delisting_returns (local lake)."""
import resolve_events as R
from test_events import NOW, derive, insert, open_lake

TERMINAL = ('cash_merger', 'stock_merger', 'stock_cash_merger')


def bar(symbol, d, close):
    return (symbol, d, close, close, close, close, 1000, 'raw', 'sip', NOW)


def test_real_terminal_overrides_parse():
    rows = [r for r in R.read_overrides() if r[2] in TERMINAL]
    assert len(rows) >= 23
    for sym, ex, et, op, _, _, other, ratio, cash, note, _ in rows:
        assert op == 'add' and note, sym
        if et != 'cash_merger':
            assert other and float(ratio) > 0, sym
        if et != 'stock_merger':
            assert float(cash) > 0, sym


def test_celg_shpg_terminal_values(tmp_path):
    lake = open_lake(tmp_path / 'lake')
    try:
        insert(lake, 'prices', [bar('CELG', '2019-11-19', 108.13), bar('CELG', '2019-11-20', 108.24),
                                bar('BMY', '2019-11-20', 56.41), bar('BMY', '2019-11-21', 56.85),
                                bar('SHPG', '2019-01-03', 175.0), bar('SHPG', '2019-01-04', 179.2),
                                bar('TAK', '2019-01-07', 18.58), bar('TAK', '2019-01-08', 19.0)])
        derive(lake, R.OVERRIDES_CSV)  # the real overrides file
        got = {s: (k, round(v, 4), last) for s, k, v, last in lake.db.execute(
            "SELECT symbol, kind, terminal_value, last_trade_date::VARCHAR FROM lake.delisting_returns "
            "WHERE symbol IN ('CELG', 'SHPG') AND status = 'applied'").fetchall()}
        assert got == {'CELG': ('stock_cash_merger', 106.41, '2019-11-20'),          # 50 + 1 x 56.41
                       'SHPG': ('stock_cash_merger', 186.636, '2019-01-04')}         # 90.99 + 5.034 x 19.00
    finally:
        lake.close()
