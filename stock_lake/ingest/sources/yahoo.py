"""Yahoo Finance stages: profiles, dividends/splits, earnings, analysts, fund profiles."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from .. import collectors

if TYPE_CHECKING:
    from stock_lake.core.lake import Lake


def normalize_dividends(body: dict[str, Any], now: str):
    events = body.get('corporate_actions') or {}
    if isinstance(events, dict):
        events = events.get('cash_dividends') or []
    return [(str(x['id']), x['symbol'], x.get('declaration_date') or x.get('declared_date'),
             x.get('ex_date'), x.get('record_date'), x.get('payable_date'), x.get('rate'),
             x.get('currency') or None, 'special' if x.get('special') else 'ordinary',
             'alpaca', json.dumps(x, sort_keys=True), now)
            for x in events if x.get('id') and x.get('symbol')]


def normalize_earnings(symbol: str, frame: Any, now: str):
    if frame is None or getattr(frame, 'empty', True):
        return []
    def num(record: Any, key: str):
        v = record.get(key)
        return None if v is None or v != v else float(v)
    rows = []
    for index, record in frame.iterrows():
        if not hasattr(index, 'isoformat'):
            continue
        ts = index.isoformat()
        rows.append((symbol, ts[:10], ts, num(record, 'EPS Estimate'), num(record, 'Reported EPS'),
                     num(record, 'Surprise(%)'), 'yfinance', now))
    return rows


def yf_profile(sym: str):
    """sector/industry/quoteType in ONE Yahoo request. Ticker.info makes three (quoteSummary with
    five modules, v7 quote, fundamentals timeseries) for fields we don't keep."""
    try:
        result = collectors.yf_summary(sym, 'assetProfile,quoteType')
    except (ImportError, AttributeError, TypeError):
        import yfinance as yf
        info = yf.Ticker(collectors.yf_ticker(sym)).info
        return info.get('sector'), info.get('industry'), info.get('quoteType')
    profile, kind = result.get('assetProfile') or {}, result.get('quoteType') or {}
    return profile.get('sector'), profile.get('industry'), kind.get('quoteType')


ANALYST_MODULES = ('upgradeDowngradeHistory,recommendationTrend,financialData,institutionOwnership,'
                   'fundOwnership,insiderHolders,majorHoldersBreakdown')
ANALYST_TABLES = ('analyst_rating_changes', 'analyst_consensus', 'top_holders', 'holder_breakdown')


def yf_raw(v: Any):
    return v.get('raw') if isinstance(v, dict) else v


def yf_epoch_date(v: Any):
    v = yf_raw(v)
    return datetime.fromtimestamp(v, timezone.utc).date().isoformat() if isinstance(v, (int, float)) else None


def yf_whole(v: Any):
    v = yf_raw(v)
    return round(v) if isinstance(v, (int, float)) else None


def analyst_rows(sym: str, res: dict[str, Any], now: str):
    """quoteSummary result -> [(table, row)] for the four analyst/holder tables."""
    out = []
    for h in (res.get('upgradeDowngradeHistory') or {}).get('history') or []:
        if isinstance(h.get('epochGradeDate'), (int, float)):
            out.append(('analyst_rating_changes', (
                sym, datetime.fromtimestamp(h['epochGradeDate'], timezone.utc), h.get('firm') or '', h.get('action'),
                h.get('fromGrade') or None, h.get('toGrade') or None, h.get('priceTargetAction') or None,
                yf_raw(h.get('currentPriceTarget')) or None, yf_raw(h.get('priorPriceTarget')) or None, now)))
    fd = res.get('financialData') or {}
    for t in (res.get('recommendationTrend') or {}).get('trend') or []:
        current = t.get('period') == '0m'
        g = (lambda k: yf_raw(fd.get(k))) if current else (lambda k: None)
        out.append(('analyst_consensus', (
            sym, now, t.get('period'), t.get('strongBuy'), t.get('buy'), t.get('hold'), t.get('sell'), t.get('strongSell'),
            g('recommendationMean'), fd.get('recommendationKey') if current else None, g('numberOfAnalystOpinions'),
            g('targetMeanPrice'), g('targetMedianPrice'), g('targetHighPrice'), g('targetLowPrice'), g('currentPrice'))))
    for module, kind in (('institutionOwnership', 'institution'), ('fundOwnership', 'fund')):
        for h in (res.get(module) or {}).get('ownershipList') or []:
            if h.get('organization'):
                out.append(('top_holders', (sym, now, kind, h['organization'], yf_epoch_date(h.get('reportDate')),
                                            yf_whole(h.get('position')), yf_raw(h.get('pctHeld')), yf_raw(h.get('value')),
                                            yf_raw(h.get('pctChange')), None, None)))
    for h in (res.get('insiderHolders') or {}).get('holders') or []:
        if h.get('name'):
            out.append(('top_holders', (sym, now, 'insider', h['name'],
                                        yf_epoch_date(h.get('positionDirectDate')) or yf_epoch_date(h.get('latestTransDate')),
                                        yf_whole(h.get('positionDirect')), None, None, None, h.get('relation'),
                                        h.get('transactionDescription'))))
    mh = res.get('majorHoldersBreakdown') or {}
    if mh:
        out.append(('holder_breakdown', (sym, now, yf_raw(mh.get('insidersPercentHeld')), yf_raw(mh.get('institutionsPercentHeld')),
                                         yf_raw(mh.get('institutionsFloatPercentHeld')), yf_whole(mh.get('institutionsCount')))))
    return out


def h_profiles(p: dict[str, Any], key: str, lake: Lake, now: str):
    def fetch(sym: str):
        return [(sym, *collectors.yf_call(lambda: yf_profile(sym), label='quoteSummary (profile)'), now)]
    return lake.load('profiles', collectors.yf_batch(p, key, 'profiles', fetch))


# yfinance Ticker.actions column -> bronze yahoo_actions.action_type
YF_ACTION_COLUMNS = {'Dividends': 'dividend', 'Stock Splits': 'split', 'Capital Gains': 'capital_gain'}


def yahoo_action_rows(sym: str, frame: Any, now: str):
    """Ticker.actions frame -> bronze yahoo_actions rows, values exactly as Yahoo returns them (0 = no event)."""
    if frame is None or getattr(frame, 'empty', True):
        return []
    return [(sym, str(day.date()), kind, float(v), now)
            for col, kind in YF_ACTION_COLUMNS.items() if col in frame.columns
            for day, v in frame[col].items() if v and v == v]


def h_dividends(p: dict[str, Any], key: str, lake: Lake, now: str):
    """Bronze: yfinance Ticker.actions (dividends, splits, capital gains; one history request per symbol) ->
    yahoo_actions as returned, and the dividends -> dividends as before. Yahoo's cash values are split-adjusted;
    scripts/derive.py converts them to as paid in silver.events_yfinance."""
    import yfinance as yf

    def fetch(sym: str):
        return yahoo_action_rows(sym, collectors.yf_call(lambda: yf.Ticker(collectors.yf_ticker(sym)).actions, label='Ticker.actions (chart)'), now)
    rows = collectors.yf_batch(p, key, 'dividends', fetch)
    # Each response is the symbol's full history on today's split basis: replace the symbol's rows, so events Yahoo
    # dropped or re-dated (and amounts on an older split basis) do not linger. Only symbols that returned rows: a
    # miss or an empty response (a glitch as often as a real "no actions") keeps what is stored.
    lake.delete_where_in('yahoo_actions', 'symbol', sorted({r[0] for r in rows}))
    n = lake.load('yahoo_actions', rows, append=True)
    n += lake.load('dividends', [(r[0], r[1], r[3], 'yfinance', now) for r in rows if r[2] == 'dividend'])
    return n


def h_earnings(p: dict[str, Any], key: str, lake: Lake, now: str):
    """Best effort; not a full historical estimates archive."""
    import yfinance as yf

    def fetch(sym: str):
        return normalize_earnings(sym, collectors.yf_call(lambda: yf.Ticker(collectors.yf_ticker(sym)).get_earnings_dates(limit=int(p.get('limit', 40))),
                                               label='Ticker.get_earnings_dates'), now)
    return lake.load('earnings_events', collectors.yf_batch(p, key, 'earnings', fetch))


def h_analysts(p: dict[str, Any], key: str, lake: Lake, now: str):
    """Analyst rating history, consensus, top holders and holder breakdown: one Yahoo request per symbol."""
    tagged = collectors.yf_batch(p, key, 'analysts', lambda sym: analyst_rows(sym, collectors.yf_call(lambda: collectors.yf_summary(sym, ANALYST_MODULES),
                                                                                  label='quoteSummary (analysts)'), now))
    n = 0
    for table in ANALYST_TABLES:
        rows = [r for t, r in tagged if t == table]
        if table == 'analyst_rating_changes' and rows:
            # history repeats on every run; append only changes not stored yet (no DELETE, so no conflicts)
            have = set(lake.db.execute('''SELECT symbol, graded_at, firm FROM lake.analyst_rating_changes
                WHERE symbol IN (SELECT unnest(?::VARCHAR[]))''', [sorted({r[0] for r in rows})]).fetchall())
            seen, fresh = set(), []
            for r in rows:
                k = (r[0], r[1], r[2])
                if k not in have and k not in seen:
                    seen.add(k)
                    fresh.append(r)
            rows = fresh
        n += lake.load(table, rows, append=True)  # snapshots carry a new observed_at
    return n


FUND_MODULES = 'fundProfile,defaultKeyStatistics,summaryDetail'


def fund_rows(sym: str, res: dict[str, Any], now: str):
    """quoteSummary result -> one fund_profiles row, values as Yahoo returns them (fractions; total assets in
    dollars: fundProfile's totalNetAssets is the category's, not the fund's). No fundProfile module (not a fund to Yahoo) -> no row."""
    fp = res.get('fundProfile') or {}
    if not fp:
        return []
    fe = fp.get('feesExpensesInvestment') or {}
    ks, sd = res.get('defaultKeyStatistics') or {}, res.get('summaryDetail') or {}
    return [(sym, now, fp.get('family'), fp.get('categoryName'), fp.get('legalType'),
             yf_raw(fe.get('annualReportExpenseRatio')), yf_raw(fe.get('netExpRatio')), yf_raw(fe.get('grossExpRatio')),
             yf_raw(fe.get('twelveBOne')), yf_raw(fe.get('frontEndSalesLoad')), yf_raw(fe.get('deferredSalesLoad')),
             yf_raw(fe.get('annualHoldingsTurnover')), yf_raw(sd.get('totalAssets')),
             yf_epoch_date(ks.get('fundInceptionDate')), yf_raw(sd.get('yield')))]


def h_fund_profiles(p: dict[str, Any], key: str, lake: Lake, now: str):
    """ETF / mutual fund fees and facts (expense ratio, loads, turnover, total assets): one Yahoo request per fund.
    A snapshot stamped with the job's observed_at, appended, so re-running builds history forward."""
    rows = collectors.yf_batch(p, key, 'fund_profiles', lambda sym: fund_rows(sym, collectors.yf_call(lambda: collectors.yf_summary(sym, FUND_MODULES),
                                                                                 label='quoteSummary (fund)'), now))
    return lake.load('fund_profiles', rows, append=True)
