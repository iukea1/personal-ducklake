"""Measured coverage of every input the study uses -> out/coverage.csv (read-only lake, aggregates only).

    .venv/bin/python research/put_call_volume/coverage.py
"""
import sys
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from research._lake import connect  # noqa: E402

SQL = """
SELECT 'Cboe put/call, ' || product AS input, min(trade_date)::VARCHAR AS first, max(trade_date)::VARCHAR AS last,
       count(*) AS sessions
FROM lake.cboe_put_call_daily WHERE product IN ('TOTAL', 'EQUITY', 'INDEX', 'SPX') AND volume_pc_ratio > 0 GROUP BY product
UNION ALL SELECT 'SPX index and VIX', min(trade_date)::VARCHAR, max(trade_date)::VARCHAR, count(*) FROM lake.market_regime_daily
UNION ALL SELECT 'Ken French market and T-bill', min(trade_date)::VARCHAR, max(trade_date)::VARCHAR, count(*)
  FROM lake.factor_returns_daily WHERE trade_date >= '2003-01-01'
UNION ALL SELECT 'SPY total return', min(trade_date)::VARCHAR, max(trade_date)::VARCHAR, count(*)
  FROM lake.prices_adjusted WHERE symbol = 'SPY'
UNION ALL SELECT 'Option volume per stock (OPRA via Alpaca)', min(trade_date)::VARCHAR, max(trade_date)::VARCHAR,
  count(DISTINCT trade_date) FROM lake.option_volume_daily WHERE class = 'equity'
"""
WHY = {
    'Cboe put/call, TOTAL': 'Cboe archive starts 2003-10-17; definition seams 2012-06-11 and 2019-10-07',
    'Cboe put/call, EQUITY': 'Cboe archive starts 2003-10-17; ETF options included before 2012-06-11',
    'Cboe put/call, INDEX': 'Cboe archive starts 2003-10-17; ETF options included before 2012-06-11',
    'Cboe put/call, SPX': 'Cboe SPX series starts 2010-07-06',
    'SPX index and VIX': 'Price index only (no dividends): used for the put/call signal tests',
    'Ken French market and T-bill': 'Ken French data lag about two months: strategy tests end there',
    'SPY total return': 'No stock prices in the lake before 2016',
    'Option volume per stock (OPRA via Alpaca)': 'Alpaca option history starts 2024-02-01',
}


def main():
    db = connect('2GB')
    df = db.execute(SQL).df()
    df['why'] = df.input.map(WHY)
    df.to_csv(HERE / 'out' / 'coverage.csv', index=False)
    print(df.to_string())


if __name__ == '__main__':
    main()
