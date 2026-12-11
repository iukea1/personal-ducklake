"""The Signals registry of the Market `today` tab: every line the app shows as a trade signal or as context, with the
study that backs it (docs/RESEARCH.md in the repo, research/<study>/README.md).

    SIGNALS = [Signal(name, study, status, fn, note), ...]

  name    the label in the Signals box
  study   the research/ folder name (linked as research/<study>/README.md on GitHub), or None for plain context
  status  'validated' (the study's verdict says act on it) or 'context' (shown, never a trigger)
  fn      fn(q) -> list[dict]: the rows that fire today (each with at least 'symbol' and 'text'); [] = nothing today
  note    one line: what the study found

Only ex-dividend early assignment is 'validated' (research/exdiv_assignment, verdict "act"). The rest are context:
earnings in life ("flag only"), insider clusters (no tradable edge at the lake's latency), unusual option volume (no
study), the SPX 16-delta put outcome by VIX bucket (research/spx_put_real_quotes: don't plan on it), officer/director
non-10b5-1 insider buys (research/insider_roles: paper), post-earnings drift on 8-K dates (research/earnings_drift_sec:
paper) and the SPX regime lines (research/spx_regime_signals: noise).
To add a signal when a study lands: write fn, append one Signal, and set status from the study's verdict. run() turns
the registry into the payload; a failing fn shows its error on its own line and never breaks the tab.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import pandas as pd

from optlab import data

STUDY_URL = 'https://github.com/iukea1/personal-ducklake/blob/main/research/{}/README.md'
STATUSES = ('validated', 'context')


@dataclass
class Signal:
    name: str
    study: str | None
    status: str
    fn: Callable[..., list[dict]]
    note: str = ''


def _exdiv(q) -> list[dict]:
    from optlab import market_ideas
    rows = {}
    for c in market_ideas.cards(q)['cards']:
        x = c.get('exdiv')
        if x and x['at_risk']:
            k = c['symbol']
            rows.setdefault(k, {'symbol': k, 'contracts': [], 'text': ''})['contracts'].append(c['contract'])
            rows[k]['text'] = (f"ex {x['ex_date']} ({x['source']}) ${x['amount']:.2f} = {x['pct_spot']:.2%} of spot; "
                               f"study at-risk rate {x.get('at_risk_train', 0):.0%} (S&P) for {x.get('bucket')}")
    return list(rows.values())


def _earnings(q) -> list[dict]:
    from optlab import market_today
    return [{'symbol': r['symbol'], 'text': f"earnings {r['date']} ({r['source']})"}
            for r in market_today.holdings_earnings(q)]


def _insiders(q) -> list[dict]:
    from optlab import market_today
    return [{'symbol': r['symbol'] or r['issuer_cik'],
             'text': f"{r['insiders']} insiders, ${r['usd']:,.0f}, roles {r['roles']}"}
            for r in market_today.insider_clusters(q)['rows']]


def _unusual(q) -> list[dict]:
    from optlab import market_today
    return [{'symbol': r['ticker'], 'text': f"{r['vol']:,} contracts, {r['mult']:.1f}x the 20-day average"}
            for r in market_today.unusual_volume(q)['rows'][:8]]


def _insider_roles(q) -> list[dict]:
    from optlab import market_today
    return [{'symbol': r['symbol'] or r['issuer_cik'],
             'text': f"{r['officers']} officer(s), {r['directors']} director(s), no 10b5-1 box, ${r['usd']:,.0f}"}
            for r in market_today.insider_clusters(q)['rows']
            if (r['officers'] + r['directors']) > 0 and r['plan_days'] == 0]


def _earnings_drift(q) -> list[dict]:
    from optlab import market_ideas
    c = market_ideas.cards(q)
    if not c['as_of']:
        return []
    lo = pd.Timestamp(c['as_of']) - pd.Timedelta(days=7)
    return [{'symbol': s, 'text': f"8-K earnings release, reaction session {e['last_8k']}"}
            for s, e in c['earnings'].items() if e.get('last_8k') and pd.Timestamp(e['last_8k']) > lo]


def _regime(q) -> list[dict]:
    from optlab import market_today
    r = market_today.regime(q)
    out = []
    if r.get('vix'):
        out.append({'symbol': 'VIX', 'text': f"{r['vix']['value']} (percentile rank {r['vix']['pct']:.0%} since 2010)"})
    if r.get('term'):
        out.append({'symbol': 'VIX/VIX3M', 'text': f"{r['term']['value']:.3f} (percentile rank {r['term']['pct']:.0%})"})
    sk = r.get('skew') or {}
    if sk.get('value') is not None:
        out.append({'symbol': 'Skew', 'text': f"{sk['value'] * 100:.1f} pts (percentile rank {sk['pct']:.0%}, SPX 2010-23 + SPY)"})
    return out


def _spx_put(q) -> list[dict]:
    from optlab import market_today
    s = market_today.study_line(q)
    return [{'symbol': 'SPX', 'text': s['text']}] if s.get('text') else []


SIGNALS: list[Signal] = [
    Signal('Ex-dividend early assignment (covered calls)', 'exdiv_assignment', 'validated', _exdiv,
           '7.2% of 0.30-delta calls with an ex-date in life were exercisable for the dividend (HOLDOUT), '
           'cost 95% of premium; rises with dividend / spot'),
    Signal('Earnings inside the option life', 'earnings_in_life', 'context', _earnings,
           'Not decided by the data: flag only'),
    Signal('Insider cluster buys', 'insider_clusters', 'context', _insiders,
           'No tradable abnormal return at the lake\'s latency (cluster - placebo +1.6 pp at 3 m, t 1.5)'),
    Signal('Insider buys by officers / directors, no 10b5-1 plan', 'insider_roles', 'context', _insider_roles,
           'Paper only: HOLDOUT +1.4 pp vs a same-stock placebo at 3 months (t 1.9); Form 4s reach the lake a median '
           '107 days late'),
    Signal('Post-earnings drift (8-K reaction day, holdings)', 'earnings_drift_sec', 'context', _earnings_drift,
           'Paper only: HOLDOUT top - bottom quintile +0.9 pp at 60 sessions (t 2.0); the short leg carries it, gone '
           'in 2025-26'),
    Signal('SPX regime at entry (VIX, VIX/VIX3M, skew)', 'spx_regime_signals', 'context', _regime,
           'Noise: no feature predicts the 45-DTE 16-delta put P&L at the 21-DTE exit (HOLDOUT top - bottom tercile '
           't -1.13 to -0.09)'),
    Signal('Unusual option volume', None, 'context', _unusual, 'No study: activity, not direction'),
    Signal('SPX 16-delta 45-DTE put, today\'s VIX bucket', 'spx_put_real_quotes', 'context', _spx_put,
           'Real quotes 2018-23: income does not reach $10k/month at $1M without tail risk'),
]


def run(q=data.q) -> list[dict]:
    """The payload of the Signals box: one entry per registered signal, its rows today and its study link."""
    out = []
    for s in SIGNALS:
        assert s.status in STATUSES, s.status
        try:
            rows, err = s.fn(q), None
        except Exception as e:  # noqa: BLE001 - one bad signal must not break the tab
            rows, err = [], f'{type(e).__name__}: {e}'
        out.append({'name': s.name, 'status': s.status, 'note': s.note, 'study': s.study,
                    'study_url': STUDY_URL.format(s.study) if s.study else None,
                    'rows': [{k: (None if isinstance(v, float) and pd.isna(v) else v) for k, v in r.items()}
                             for r in rows], 'error': err})
    return out
