"""Market Overview "Credit risk vs option volatility" lookup (GET /api/credit/{symbol}): one stock's balance-sheet
default risk, what its options price, and how the two moved together.

Method (same definitions as research/ai_infra_credit, which tested them on 36 AI-infrastructure names; Optlab never
imports stock-lake code, so they are restated here):
  Fundamentals  lake.silver.financial_facts, us-gaap USD facts of the symbol's CIK, the latest filing per period;
                known_at = the first filing date of the quarter's balance sheet (point in time for the daily series).
  Debt          per quarter end Q: each tagging style's total (combined, LongTermDebt + short-term, noncurrent +
                current, debt-and-leases, notes, REIT notes, convertible, instrument carrying) at its latest period
                within 200 days of Q, the largest of them; finance leases added when the style excludes them.
  Flows         the longest duration (<= 380 d) ending within 7 days of Q, operating income's own first, annualized:
                revenue, operating income, D&A, interest, operating cash flow, capex. EBITDA = op income + D&A.
  Ratios        net debt / EBITDA, EBITDA / interest, Altman Z'' (6.56 WC/TA + 3.26 RE/TA + 6.72 EBIT/TA + 1.05
                equity/liabilities), debt due in 12 months (maturity table, else current debt).
  Merton        Bharath-Shumway naive, risk-neutral, T = 1: E = market cap (split-adjusted close x shares filed
                before the session, valuation_daily's rule), F = due 12 m + half the rest, sigma_E = iv30 (or
                252-session realized vol), r = 1-year par yield. PD = Phi(-DD).
  Flag          high if >= 2 of {PD(iv) > 2%, Z'' < 1.1, EBITDA / interest < 2, net debt / EBITDA > 5 (or EBITDA
                <= 0 with net debt)}; elevated if 1; low otherwise.
  Options       iv30 / IV rank (iv_daily, iv_rank_daily); 30-day put skew = IV(25-delta put) - IV(50-delta put) on
                the 20-45 DTE expiration nearest 30 days (option_greeks_daily); 1-year tail = risk-neutral
                P(S < spot/2) from the put struck nearest half of spot on the longest 180-450 DTE expiration,
                annualized; put/call volume over 20 sessions vs its 1-year median (option_volume_daily).
  Co-movement   market leverage = F / (F + E) per session (debt known on that session); Spearman of levels and of
                daily changes against iv30 and skew, and 60-session rolling Pearson of daily changes. Leverage uses
                no option price, so the correlation is not built in (Merton PD uses iv30 and is left out of it).
Every SQL reads the symbol from a registered one-row frame, never from the SQL text.
"""
from __future__ import annotations

import math
import re
import time
from datetime import date, timedelta

import numpy as np
import pandas as pd

from optlab import data

SYMBOL_RE = re.compile(r'^[A-Z][A-Z0-9.\-]{0,9}$')
ROLL = 60               # sessions in the rolling correlation
STALE_DAYS = 200       # a balance sheet older than this before the last session is stale
WORST = 999.0          # net debt / EBITDA with EBITDA <= 0 and net debt > 0; coverage with no interest
SERIES_START = '2024-01-02'

INSTANT = [
    'Assets', 'AssetsCurrent', 'Liabilities', 'LiabilitiesCurrent', 'LiabilitiesAndStockholdersEquity',
    'StockholdersEquity', 'StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest',
    'RetainedEarningsAccumulatedDeficit', 'CashAndCashEquivalentsAtCarryingValue',
    'CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents', 'ShortTermInvestments',
    'MarketableSecuritiesCurrent', 'AvailableForSaleSecuritiesDebtSecuritiesCurrent', 'OperatingLeaseLiability',
    'FinanceLeaseLiability', 'LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths',
    'DebtLongtermAndShorttermCombinedAmount', 'LongTermDebt', 'ShortTermBorrowings', 'CommercialPaper',
    'LongTermDebtNoncurrent', 'LongTermDebtCurrent', 'DebtCurrent', 'DebtAndCapitalLeaseObligations',
    'LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities', 'LongTermDebtAndCapitalLeaseObligations',
    'LongTermDebtAndCapitalLeaseObligationsCurrent', 'ConvertibleDebt', 'ConvertibleDebtNoncurrent',
    'ConvertibleDebtCurrent', 'ConvertibleLongTermNotesPayable', 'ConvertibleNotesPayable', 'LongTermNotesPayable',
    'LongTermNotesAndLoans', 'NotesPayableCurrent', 'LoansPayableCurrent', 'SeniorNotes', 'SecuredDebt',
    'UnsecuredDebt', 'LineOfCredit', 'SeniorLongTermNotes', 'DebtInstrumentCarryingAmount']
REVENUE = ['Revenues', 'RevenueFromContractWithCustomerExcludingAssessedTax',
           'RevenueFromContractWithCustomerIncludingAssessedTax']
PRETAX = ['IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest',
          'IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments']
DA = ['DepreciationDepletionAndAmortization', 'DepreciationAmortizationAndAccretionNet', 'DepreciationAndAmortization',
      'Depreciation']
INTEREST = ['InterestExpense', 'InterestExpenseNonoperating', 'InterestExpenseDebt', 'InterestAndDebtExpense']
OCF = ['NetCashProvidedByUsedInOperatingActivities', 'NetCashProvidedByUsedInOperatingActivitiesContinuingOperations']
CAPEX = ['PaymentsToAcquirePropertyPlantAndEquipment', 'PaymentsToAcquireProductiveAssets',
         'PaymentsForCapitalImprovements']
FLOW = REVENUE + ['OperatingIncomeLoss'] + PRETAX + DA + INTEREST + ['InterestPaidNet'] + OCF + CAPEX
_concepts = ', '.join(f"'{c}'" for c in INSTANT + FLOW)

IDENT_SQL = """
SELECT (SELECT symbol FROM s) AS symbol,
       (SELECT issuer_cik FROM lake.issuer_links WHERE symbol = (SELECT symbol FROM s) LIMIT 1) AS issuer_cik,
       (SELECT sector FROM lake.silver.profiles WHERE symbol = (SELECT symbol FROM s) AND sector IS NOT NULL LIMIT 1) AS sector,
       (SELECT industry FROM lake.silver.profiles WHERE symbol = (SELECT symbol FROM s) AND industry IS NOT NULL LIMIT 1) AS industry,
       (SELECT max(trade_date) FROM lake.prices_adjusted WHERE symbol = (SELECT symbol FROM s)) AS trade_date"""

NAME_SQL = """
SELECT any_value(name) AS name, bool_or(taxonomy = 'ifrs-full') AS ifrs, bool_or(taxonomy = 'us-gaap') AS usgaap
FROM (SELECT e.name, NULL AS taxonomy FROM lake.silver.sec_entities e WHERE e.issuer_cik = (SELECT cik FROM s)
      UNION ALL
      SELECT NULL, f.taxonomy FROM lake.silver.financial_facts f
      WHERE f.issuer_cik = (SELECT cik FROM s) AND f.concept = 'Assets' AND f.period_start IS NULL)"""

FACTS_SQL = f"""
SELECT concept, period_start, period_end, arg_max(value, filed_date) AS value, min(filed_date) AS known
FROM lake.silver.financial_facts
WHERE issuer_cik = (SELECT cik FROM s) AND taxonomy = 'us-gaap' AND unit = 'USD' AND concept IN ({_concepts})
GROUP BY ALL"""

DAILY_SQL = """
WITH p AS (
  SELECT trade_date, close_adj, return_tr_clean FROM lake.prices_adjusted WHERE symbol = (SELECT symbol FROM s) AND traded
), px AS (
  SELECT p.trade_date, p.close_adj * sh.shares AS market_cap,
         stddev_samp(p.return_tr_clean) OVER w * sqrt(252) AS rv252, count(p.return_tr_clean) OVER w AS rv_n
  FROM p ASOF LEFT JOIN (SELECT filed_date, shares FROM lake.shares_outstanding WHERE issuer_cik = (SELECT cik FROM s)) sh
    ON p.trade_date > sh.filed_date
  WINDOW w AS (ORDER BY p.trade_date ROWS BETWEEN 251 PRECEDING AND CURRENT ROW)
), iv AS (
  SELECT trade_date, iv30 FROM lake.iv_daily WHERE ticker = (SELECT symbol FROM s) AND trade_date >= DATE '{start}'
), sk AS (
  WITH c AS (
    SELECT trade_date, expiration, dte,
           arg_min(iv, abs(delta + 0.25)) AS iv25, min(abs(delta + 0.25)) AS e25,
           arg_min(iv, abs(delta + 0.50)) AS iv50, min(abs(delta + 0.50)) AS e50
    FROM lake.option_greeks_daily
    WHERE ticker = (SELECT symbol FROM s) AND kind = 'P' AND iv IS NOT NULL AND dte BETWEEN 20 AND 45
      AND trade_date >= DATE '{start}'
    GROUP BY ALL
  )
  SELECT trade_date, iv25 - iv50 AS skew30 FROM c WHERE e25 <= 0.07 AND e50 <= 0.07
  QUALIFY row_number() OVER (PARTITION BY trade_date ORDER BY abs(dte - 30), expiration) = 1
)
SELECT px.trade_date, px.market_cap, CASE WHEN px.rv_n >= 120 THEN px.rv252 END AS rv252, iv.iv30, sk.skew30
FROM px LEFT JOIN iv USING (trade_date) LEFT JOIN sk USING (trade_date)
WHERE px.trade_date >= DATE '{start}'
ORDER BY px.trade_date"""

LATEST_SQL = """
WITH last AS (SELECT max(trade_date) AS d FROM lake.iv_daily WHERE ticker = (SELECT symbol FROM s)),
g AS (
  SELECT trade_date, expiration, strike, dte, spot, r, q, iv FROM lake.option_greeks_daily
  WHERE ticker = (SELECT symbol FROM s) AND kind = 'P' AND iv IS NOT NULL AND dte BETWEEN 180 AND 450
    AND trade_date BETWEEN (SELECT d FROM last) - 10 AND (SELECT d FROM last) AND strike BETWEEN 0.4 * spot AND 0.6 * spot
  QUALIFY row_number() OVER (PARTITION BY trade_date ORDER BY expiration DESC, abs(strike / spot - 0.5)) = 1
), pcs AS (
  SELECT trade_date, row_number() OVER (ORDER BY trade_date DESC) AS k FROM lake.sessions
  WHERE trade_date <= (SELECT d FROM last) ORDER BY trade_date DESC LIMIT 272
), pcd AS (
  SELECT v.trade_date, pcs.k, sum(volume) FILTER (kind = 'P') AS pv, sum(volume) FILTER (kind = 'C') AS cv
  FROM lake.option_volume_daily v JOIN pcs USING (trade_date) WHERE v.ticker = (SELECT symbol FROM s) GROUP BY ALL
)
SELECT (SELECT d FROM last) AS as_of,
       (SELECT iv_rank_252 FROM lake.iv_rank_daily WHERE ticker = (SELECT symbol FROM s) AND trade_date <= (SELECT d FROM last)
        ORDER BY trade_date DESC LIMIT 1) AS iv_rank,
       (SELECT median(dte) FROM g) AS tail_dte, (SELECT median(strike / spot) FROM g) AS tail_k,
       (SELECT median((ln(spot / strike) + (r - q - iv * iv / 2) * (dte / 365.0)) / (iv * sqrt(dte / 365.0))) FROM g) AS tail_d2,
       (SELECT sum(pv) FILTER (k <= 20) / nullif(sum(cv) FILTER (k <= 20), 0) FROM pcd) AS pc20,
       (SELECT median(pv / nullif(cv, 0)) FILTER (k > 20) FROM pcd) AS pc_med,
       (SELECT r_1y FROM lake.rates_daily WHERE trade_date <= (SELECT d FROM last) ORDER BY trade_date DESC LIMIT 1) AS r_1y,
       (SELECT count(*) FROM lake.silver.sec_filings f JOIN lake.silver.sec_filing_items i USING (accession_number)
        WHERE f.issuer_cik = (SELECT cik FROM s) AND f.form IN ('8-K', '8-K/A') AND i.items LIKE '%2.03%'
          AND f.filing_date > (SELECT d FROM last) - 365) AS n_203"""

EVENTS_SQL = """
SELECT f.filing_date, i.items, f.document_url FROM lake.silver.sec_filings f
JOIN lake.silver.sec_filing_items i USING (accession_number)
WHERE f.issuer_cik = (SELECT cik FROM s) AND f.form IN ('8-K', '8-K/A') AND i.items LIKE '%2.03%'
  AND f.filing_date >= DATE '{start}'
ORDER BY f.filing_date DESC LIMIT 25"""


def phi(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def _f(x) -> float | None:
    """A JSON-safe float (None for NaN/inf/None)."""
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _d(x) -> str | None:
    return None if x is None or (isinstance(x, float) and math.isnan(x)) or pd.isna(x) else pd.Timestamp(x).strftime('%Y-%m-%d')


# ------------------------------------------------------------------------------------- quarterly fundamentals

def _debt_defs(v: dict) -> list[tuple[str, float, bool]]:
    """Every debt total one period's facts support: (style, total, finance leases already inside)."""
    g = v.get
    stb, cp = g('ShortTermBorrowings') or 0.0, g('CommercialPaper') or 0.0
    out = []
    if g('DebtLongtermAndShorttermCombinedAmount') is not None:
        out.append(('combined', g('DebtLongtermAndShorttermCombinedAmount'), False))
    if g('LongTermDebt') is not None:
        out.append(('ltd', g('LongTermDebt') + stb + cp, False))
    if g('LongTermDebtNoncurrent') is not None:
        cur = g('LongTermDebtCurrent') if g('LongTermDebtCurrent') is not None else (g('DebtCurrent') or 0.0)
        out.append(('ltd_parts', g('LongTermDebtNoncurrent') + cur + stb + cp, False))
    dcl = g('DebtAndCapitalLeaseObligations')
    if dcl is None:
        dcl = g('LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities')
    if dcl is None and g('LongTermDebtAndCapitalLeaseObligations') is not None:
        dcl = g('LongTermDebtAndCapitalLeaseObligations') + (g('LongTermDebtAndCapitalLeaseObligationsCurrent') or 0.0)
    if dcl is not None:
        out.append(('debt_and_leases', dcl + stb, True))
    notes_lt = g('LongTermNotesAndLoans') if g('LongTermNotesAndLoans') is not None else g('LongTermNotesPayable')
    if any(g(k) is not None for k in ('LongTermNotesAndLoans', 'LongTermNotesPayable', 'NotesPayableCurrent', 'LoansPayableCurrent')):
        out.append(('notes', (notes_lt or 0.0) + (g('NotesPayableCurrent') or 0.0) + (g('LoansPayableCurrent') or 0.0) + stb + cp, False))
    reit = sum(g(k) or 0.0 for k in ('SeniorNotes', 'SecuredDebt', 'UnsecuredDebt', 'LineOfCredit', 'SeniorLongTermNotes'))
    if reit:
        out.append(('reit_notes', reit, False))
    conv = g('ConvertibleDebt')
    if conv is None and g('ConvertibleDebtNoncurrent') is not None:
        conv = g('ConvertibleDebtNoncurrent') + (g('ConvertibleDebtCurrent') or 0.0)
    if conv is None:
        conv = g('ConvertibleLongTermNotesPayable') if g('ConvertibleLongTermNotesPayable') is not None else g('ConvertibleNotesPayable')
    if conv is not None:
        out.append(('convertible', conv + stb, False))
    if g('DebtInstrumentCarryingAmount') is not None:
        out.append(('instrument_carrying', g('DebtInstrumentCarryingAmount'), False))
    return out


def quarters(facts: pd.DataFrame) -> list[dict]:
    """One dict per balance-sheet date (Assets instant), oldest first, with the ratios of that quarter."""
    if facts.empty:
        return []
    facts = facts.copy()
    facts['period_end'] = pd.to_datetime(facts.period_end)
    facts['period_start'] = pd.to_datetime(facts.period_start)
    facts['known'] = pd.to_datetime(facts.known)
    inst = facts[facts.period_start.isna()]
    flow = facts[facts.period_start.notna()]
    by_end = {e: dict(zip(g.concept, g.value)) for e, g in inst.groupby('period_end')}
    known_by_end = inst[inst.concept == 'Assets'].set_index('period_end').known.to_dict()
    ends = sorted(known_by_end)
    # each style's total per period end, for the "latest within 200 days" rule
    styles: dict[str, list[tuple[pd.Timestamp, float, bool]]] = {}
    fin_lease: list[tuple[pd.Timestamp, float]] = []
    due: list[tuple[pd.Timestamp, float]] = []
    for e in sorted(by_end):
        v = by_end[e]
        for name, total, incl in _debt_defs(v):
            styles.setdefault(name, []).append((e, total, incl))
        if v.get('FinanceLeaseLiability') is not None:
            fin_lease.append((e, v['FinanceLeaseLiability']))
        if v.get('LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths') is not None:
            due.append((e, v['LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths']))

    def latest(rows, q):
        hit = [r for r in rows if q - pd.Timedelta(days=200) <= r[0] <= q]
        return hit[-1] if hit else None

    out = []
    for q in ends:
        v = by_end.get(q, {})
        cand = [latest(rows, q) for rows in styles.values()]
        cand = [(name, c) for name, c in zip(styles, cand) if c is not None]
        if cand:
            style, (d_asof, core, incl) = max(cand, key=lambda t: t[1][1])
            fl = latest(fin_lease, q)
            debt = core + (0.0 if incl or fl is None else fl[1])
        else:
            style, d_asof, debt = None, None, 0.0
        cash = (v.get('CashAndCashEquivalentsAtCarryingValue') if v.get('CashAndCashEquivalentsAtCarryingValue') is not None
                else v.get('CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents')) or 0.0
        sti = max([v[k] for k in ('ShortTermInvestments', 'MarketableSecuritiesCurrent',
                                  'AvailableForSaleSecuritiesDebtSecuritiesCurrent') if v.get(k) is not None], default=0.0)
        cash += sti
        dd = latest(due, q)
        cur_debt = sum(v.get(k) or 0.0 for k in ('LongTermDebtCurrent', 'ShortTermBorrowings', 'CommercialPaper',
                                                  'NotesPayableCurrent', 'LoansPayableCurrent'))
        due_12m = min(dd[1] if dd else cur_debt, debt) if debt > 0 else 0.0
        # flows over the longest window ending at q (operating income's own windows first)
        w = flow[(flow.period_end - q).abs() <= pd.Timedelta(days=7)]
        w = w.assign(days=(w.period_end - w.period_start).dt.days)
        w = w[(w.days >= 80) & (w.days <= 380)]
        ann = rev = rev_prior = ebit = ebitda = interest = ocf = capex = None
        if not w.empty:
            oi = w[w.concept == 'OperatingIncomeLoss']
            pick = (oi if not oi.empty else w).sort_values('days').iloc[-1]
            s0, e0, days = pick.period_start, pick.period_end, int(pick.days)
            ann = 365.0 / days
            cur = w[((w.period_start - s0).abs() <= pd.Timedelta(days=7)) & ((w.period_end - e0).abs() <= pd.Timedelta(days=7))]
            cv = dict(zip(cur.concept, cur.value))
            pri = flow[((flow.period_end - (e0 - pd.Timedelta(days=365))).abs() <= pd.Timedelta(days=10))
                       & ((flow.period_start - (s0 - pd.Timedelta(days=365))).abs() <= pd.Timedelta(days=10))]
            pv = dict(zip(pri.concept, pri.value))
            first = lambda d, ks: next((d[k] for k in ks if d.get(k) is not None), None)  # noqa: E731
            rev = max([cv[k] for k in REVENUE if cv.get(k) is not None], default=None)
            rev_prior = max([pv[k] for k in REVENUE if pv.get(k) is not None], default=None)
            interest_raw = first(cv, INTEREST)
            if interest_raw is None:
                interest_raw = cv.get('InterestPaidNet')
            op = cv.get('OperatingIncomeLoss')
            pretax = first(cv, PRETAX)
            ebit_raw = op if op is not None else (pretax + (interest_raw or 0.0) if pretax is not None else None)
            da = first(cv, DA) or 0.0
            if ebit_raw is not None:
                ebit = ebit_raw * ann
                ebitda = (ebit_raw + da) * ann
            interest = interest_raw * ann if interest_raw is not None else None
            o = first(cv, OCF)
            ocf = o * ann if o is not None else None
            cx = max([cv[k] for k in CAPEX if cv.get(k) is not None], default=None)
            capex = cx * ann if cx is not None else None
        net_debt = debt - cash
        if ebitda is None:
            nd_ebitda = None
        elif ebitda > 0:
            nd_ebitda = net_debt / ebitda
        else:
            nd_ebitda = WORST if net_debt > 0 else -1.0
        if ebitda is None or (interest is None and debt > 0):
            coverage = None
        elif not interest or interest <= 0:
            coverage = WORST if debt <= 0 or ebitda > 0 else -WORST
        else:
            coverage = ebitda / interest
        a, liab = v.get('Assets'), v.get('Liabilities')
        eq = v.get('StockholdersEquity') if v.get('StockholdersEquity') is not None else v.get(
            'StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest')
        if liab is None and v.get('LiabilitiesAndStockholdersEquity') is not None and eq is not None:
            liab = v['LiabilitiesAndStockholdersEquity'] - eq
        z2 = None
        if None not in (a, v.get('AssetsCurrent'), v.get('LiabilitiesCurrent'), v.get('RetainedEarningsAccumulatedDeficit'),
                        eq, liab, ebit) and a and liab:
            z2 = (6.56 * (v['AssetsCurrent'] - v['LiabilitiesCurrent']) / a + 3.26 * v['RetainedEarningsAccumulatedDeficit'] / a
                  + 6.72 * ebit / a + 1.05 * eq / liab)
        out.append({'period_end': q, 'known': known_by_end[q], 'debt': debt, 'debt_style': style,
                    'debt_asof': d_asof, 'cash': cash, 'net_debt': net_debt, 'due_12m': due_12m,
                    'op_lease': v.get('OperatingLeaseLiability'), 'equity_book': eq,
                    'revenue': rev, 'rev_growth': (rev / rev_prior - 1) if rev and rev_prior else None,
                    'ebitda': ebitda, 'interest': interest, 'nd_ebitda': nd_ebitda, 'coverage': coverage,
                    'fcf': (ocf - (capex or 0.0)) if ocf is not None else None, 'z2': z2,
                    'flow_days': int(365 / ann) if ann else None})
    return out


def merton(e: float | None, debt: float, due: float, sig_e: float | None, r: float) -> tuple[float | None, float | None]:
    """(distance to default, 1-year default probability); (None, 0) with no debt; (None, None) without inputs."""
    if not e or not sig_e or not math.isfinite(sig_e) or sig_e <= 0:
        return None, None
    if debt <= 0:
        return None, 0.0
    f = due + 0.5 * (debt - due)
    sig_d = 0.05 + 0.25 * sig_e
    sig_v = e / (e + f) * sig_e + f / (e + f) * sig_d
    dd = (math.log((e + f) / f) + (r - sig_v ** 2 / 2)) / sig_v
    return dd, phi(-dd)


def flag_of(pd_iv, z2, coverage, nd_ebitda) -> tuple[str, list[str]]:
    hits = []
    if pd_iv is not None and pd_iv > 0.02:
        hits.append('pd')
    if z2 is not None and z2 < 1.1:
        hits.append('z2')
    if coverage is not None and coverage < 2:
        hits.append('coverage')
    if nd_ebitda is not None and nd_ebitda > 5:
        hits.append('leverage')
    return ('high' if len(hits) >= 2 else 'elevated' if hits else 'low'), hits


# ------------------------------------------------------------------------------------- correlation

def _spearman(a: pd.Series, b: pd.Series) -> tuple[float | None, int]:
    m = pd.concat([a, b], axis=1).dropna()
    if len(m) < 20:
        return None, len(m)
    return _f(m.iloc[:, 0].rank().corr(m.iloc[:, 1].rank())), len(m)


def comovement(d: pd.DataFrame) -> dict:
    """Spearman of levels and of daily changes (leverage vs iv30, leverage vs skew), rolling Pearson of changes."""
    out = {'pairs': []}
    dl = d.leverage.diff()
    for key, label in (('iv30', 'iv30'), ('skew30', '30-day put skew')):
        lv, ln = _spearman(d.leverage, d[key])
        cv, cn = _spearman(dl, d[key].diff())
        out['pairs'].append({'key': key, 'label': label, 'level_rho': lv, 'level_n': ln, 'change_rho': cv, 'change_n': cn})
    roll = pd.DataFrame({'d_lev': dl, 'd_iv': d.iv30.diff(), 'd_skew': d.skew30.diff()})
    out['rolling'] = {
        'iv30': [_f(x) for x in roll.d_lev.rolling(ROLL, min_periods=ROLL // 2).corr(roll.d_iv)],
        'skew30': [_f(x) for x in roll.d_lev.rolling(ROLL, min_periods=ROLL // 2).corr(roll.d_skew)],
    }
    return out


# ------------------------------------------------------------------------------------- payload

def lookup(symbol: str, q=data.q) -> dict:
    """The whole payload for one symbol (memoized MEMO_TTL per symbol). ValueError for a malformed symbol,
    LookupError when the lake has no prices for it."""
    sym = (symbol or '').strip().upper()
    if not SYMBOL_RE.match(sym):
        raise ValueError(f"'{symbol}' is not a ticker (letters, digits, '.' or '-', up to 10)")
    return data._gmemoized(('credit', sym), lambda: _build(sym, q))


def _build(sym: str, q) -> dict:
    t0 = time.time()
    s = pd.DataFrame({'symbol': [sym]})
    ident = q(IDENT_SQL, s=s)
    if ident.empty or pd.isna(ident.trade_date.iloc[0]):
        raise LookupError(f'{sym}: no prices in the lake (check the ticker)')
    row = ident.iloc[0]
    cik = row.issuer_cik if isinstance(row.issuer_cik, str) and row.issuer_cik else None
    sc = pd.DataFrame({'symbol': [sym], 'cik': [cik or '']})
    notes: list[str] = []
    name = None
    qs: list[dict] = []
    if cik:
        nm = q(NAME_SQL, s=sc)
        name = nm.name.iloc[0] if not nm.empty else None
        qs = quarters(q(FACTS_SQL, s=sc))
        ifrs, usgaap = (bool(nm[c].fillna(False).iloc[0]) if not nm.empty else False for c in ('ifrs', 'usgaap'))
        if not qs and ifrs and not usgaap:
            notes.append('This company reports under IFRS (a foreign filer): its balance sheet is not in us-gaap XBRL, '
                         'so no credit ratios are shown.')
        elif not qs:
            notes.append('No us-gaap balance sheet in the SEC data for this company.')
    else:
        notes.append('No SEC filer is linked to this ticker (an ETF, a fund or a foreign listing): no credit ratios.')

    daily = q(DAILY_SQL.format(start=SERIES_START), s=sc)
    daily['trade_date'] = pd.to_datetime(daily.trade_date)
    latest = q(LATEST_SQL, s=sc).iloc[0]
    r_1y = _f(latest.r_1y) or 0.04

    # debt known on each session (point in time: the quarter's first filing date)
    if qs:
        qd = pd.DataFrame([{'known': x['known'], 'debt': x['debt'], 'due': x['due_12m']} for x in qs]).sort_values('known')
        daily = pd.merge_asof(daily.sort_values('trade_date'), qd, left_on='trade_date', right_on='known', direction='backward')
        fpt = daily.due + 0.5 * (daily.debt - daily.due)
        daily['leverage'] = np.where(daily.debt > 0, fpt / (fpt + daily.market_cap), 0.0)
        daily.loc[daily.debt.isna() | daily.market_cap.isna(), 'leverage'] = np.nan
    else:
        daily['debt'] = daily['due'] = daily['leverage'] = np.nan
    daily['pd_iv'] = [merton(_f(e), debt, due, _f(iv), r_1y)[1] if _f(debt) is not None else None
                      for e, debt, due, iv in zip(daily.market_cap, daily.debt, daily.due, daily.iv30)]

    last_q = qs[-1] if qs else None
    snap = None
    if last_q:
        e = _f(daily.market_cap.dropna().iloc[-1]) if daily.market_cap.notna().any() else None
        iv_now = _f(daily.iv30.dropna().iloc[-1]) if daily.iv30.notna().any() else None
        rv_now = _f(daily.rv252.dropna().iloc[-1]) if daily.rv252.notna().any() else None
        dd_iv, p_iv = merton(e, last_q['debt'], last_q['due_12m'], iv_now, r_1y)
        _, p_rv = merton(e, last_q['debt'], last_q['due_12m'], rv_now, r_1y)
        flag, hits = flag_of(p_iv, last_q['z2'], last_q['coverage'], last_q['nd_ebitda'])
        stale = (pd.Timestamp(row.trade_date) - last_q['period_end']).days > STALE_DAYS
        if stale:
            notes.append(f"The latest balance sheet is from {last_q['period_end']:%Y-%m-%d}, more than {STALE_DAYS} days "
                         'old: the ratios may be out of date.')
        snap = {'period_end': _d(last_q['period_end']), 'known': _d(last_q['known']), 'stale': stale,
                'debt': _f(last_q['debt']), 'debt_style': last_q['debt_style'], 'debt_asof': _d(last_q['debt_asof']),
                'cash': _f(last_q['cash']), 'net_debt': _f(last_q['net_debt']), 'due_12m': _f(last_q['due_12m']),
                'due_cash': _f(last_q['due_12m'] / last_q['cash']) if last_q['cash'] > 0 else None,
                'op_lease': _f(last_q['op_lease']), 'ebitda': _f(last_q['ebitda']), 'interest': _f(last_q['interest']),
                'nd_ebitda': _f(last_q['nd_ebitda']), 'coverage': _f(last_q['coverage']), 'z2': _f(last_q['z2']),
                'fcf': _f(last_q['fcf']), 'rev_growth': _f(last_q['rev_growth']), 'flow_days': last_q['flow_days'],
                'market_cap': e, 'dd_iv': _f(dd_iv), 'pd_iv': _f(p_iv), 'pd_rv': _f(p_rv),
                'leverage': _f(daily.leverage.dropna().iloc[-1]) if daily.leverage.notna().any() else None,
                'flag': flag, 'hits': hits, 'n_203': int(latest.n_203 or 0)}

    tail_p = tail_haz = None
    if _f(latest.tail_d2) is not None and _f(latest.tail_dte):
        tail_p = phi(-float(latest.tail_d2))
        tail_haz = 1 - (1 - tail_p) ** (365.0 / float(latest.tail_dte))
    has_opts = daily.iv30.notna().any()
    if not has_opts:
        notes.append('No implied volatility for this ticker (no listed options with enough trades): the option side is empty.')
    opts = {'as_of': _d(latest.as_of), 'iv30': _f(daily.iv30.dropna().iloc[-1]) if has_opts else None,
            'iv_rank': _f(latest.iv_rank),
            'skew30': _f(daily.skew30.dropna().iloc[-1]) if daily.skew30.notna().any() else None,
            'tail_haz': _f(tail_haz), 'tail_dte': _f(latest.tail_dte), 'tail_k': _f(latest.tail_k),
            'pc20': _f(latest.pc20), 'pc_med': _f(latest.pc_med),
            'rv252': _f(daily.rv252.dropna().iloc[-1]) if daily.rv252.notna().any() else None}

    co = comovement(daily) if qs and has_opts else None
    events = q(EVENTS_SQL.format(start=SERIES_START), s=sc) if cik else pd.DataFrame()
    return {
        'symbol': sym, 'name': name, 'cik': cik, 'sector': None if pd.isna(row.sector) else row.sector,
        'industry': None if pd.isna(row.industry) else row.industry,
        'as_of': _d(row.trade_date), 'r_1y': r_1y, 'credit': snap, 'options': opts, 'notes': notes,
        'series': {'date': [_d(x) for x in daily.trade_date], 'leverage': [_f(x) for x in daily.leverage],
                   'iv30': [_f(x) for x in daily.iv30], 'skew30': [_f(x) for x in daily.skew30],
                   'pd_iv': [_f(x) for x in daily.pd_iv], 'debt': [_f(x) for x in daily.debt],
                   'market_cap': [_f(x) for x in daily.market_cap]},
        'comovement': co,
        'quarters': [{'period_end': _d(x['period_end']), 'known': _d(x['known']), 'debt': _f(x['debt']),
                      'cash': _f(x['cash']), 'nd_ebitda': _f(x['nd_ebitda']), 'coverage': _f(x['coverage']),
                      'z2': _f(x['z2']), 'rev_growth': _f(x['rev_growth'])}
                     for x in qs if x['period_end'] >= pd.Timestamp(SERIES_START) - pd.Timedelta(days=120)],
        'debt_events': [{'date': _d(r.filing_date), 'items': r.items, 'url': r.document_url} for r in events.itertuples()],
        'seconds': round(time.time() - t0, 2),
    }
