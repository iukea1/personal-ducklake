-- AI-infrastructure credit study: TEMP tables only, read-only lake. {AS_OF} = snapshot session, {AGO} = the session
-- three months earlier (option-metric change). Statements are split on ";\n" by report.py.

CREATE OR REPLACE TEMP TABLE uni AS
SELECT * FROM (VALUES
  ('CRWV', 'neocloud'), ('NBIS', 'neocloud'),
  ('APLD', 'dc_host'), ('IREN', 'dc_host'), ('CIFR', 'dc_host'), ('WULF', 'dc_host'), ('CORZ', 'dc_host'),
  ('HUT', 'dc_host'), ('BTDR', 'dc_host'), ('GLXY', 'dc_host'),
  ('ORCL', 'hyperscaler'), ('META', 'hyperscaler'), ('MSFT', 'hyperscaler'), ('GOOGL', 'hyperscaler'),
  ('AMZN', 'hyperscaler'),
  ('NVDA', 'hardware'), ('AMD', 'hardware'), ('AVGO', 'hardware'), ('MU', 'hardware'), ('SMCI', 'hardware'),
  ('DELL', 'hardware'), ('HPE', 'hardware'), ('ANET', 'hardware'), ('CLS', 'hardware'), ('CRDO', 'hardware'),
  ('ALAB', 'hardware'), ('COHR', 'hardware'), ('LITE', 'hardware'),
  ('VRT', 'power_cooling'), ('VST', 'power_cooling'), ('CEG', 'power_cooling'), ('TLN', 'power_cooling'),
  ('OKLO', 'power_cooling'), ('BE', 'power_cooling'),
  ('DLR', 'dc_reit'), ('EQIX', 'dc_reit')
) t(symbol, grp);

CREATE OR REPLACE TEMP TABLE uc AS
SELECT u.symbol, u.grp, v.issuer_cik, v.market_cap, v.close
FROM uni u LEFT JOIN lake.valuation_daily v ON v.symbol = u.symbol AND v.trade_date = DATE '{AS_OF}';

-- us-gaap USD facts as known on AS_OF: one value per (cik, concept, period), from the latest filing that reported it
CREATE OR REPLACE TEMP TABLE ff AS
SELECT issuer_cik, concept, period_start, period_end, value
FROM lake.silver.financial_facts
WHERE issuer_cik IN (SELECT issuer_cik FROM uc WHERE issuer_cik IS NOT NULL)
  AND taxonomy = 'us-gaap' AND unit = 'USD' AND filed_date <= DATE '{AS_OF}'
  AND concept IN (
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
    'ConvertibleDebtCurrent', 'ConvertibleLongTermNotesPayable', 'ConvertibleNotesPayable',
    'ConvertibleNotesPayableCurrent', 'LongTermNotesPayable', 'LongTermNotesAndLoans', 'NotesPayableCurrent',
    'LoansPayableCurrent', 'SeniorNotes', 'SecuredDebt', 'UnsecuredDebt', 'LineOfCredit', 'SeniorLongTermNotes',
    'DebtInstrumentCarryingAmount',
    'Revenues', 'RevenueFromContractWithCustomerExcludingAssessedTax',
    'RevenueFromContractWithCustomerIncludingAssessedTax', 'OperatingIncomeLoss',
    'IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest',
    'IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments',
    'DepreciationDepletionAndAmortization', 'DepreciationAmortizationAndAccretionNet', 'DepreciationAndAmortization',
    'Depreciation', 'InterestExpense', 'InterestExpenseNonoperating', 'InterestExpenseDebt', 'InterestAndDebtExpense',
    'InterestPaidNet', 'NetCashProvidedByUsedInOperatingActivities',
    'NetCashProvidedByUsedInOperatingActivitiesContinuingOperations', 'PaymentsToAcquirePropertyPlantAndEquipment',
    'PaymentsToAcquireProductiveAssets', 'PaymentsForCapitalImprovements')
QUALIFY row_number() OVER (PARTITION BY issuer_cik, concept, period_start, period_end
                           ORDER BY filed_date DESC, accession_number DESC) = 1;

-- latest balance-sheet date per issuer
CREATE OR REPLACE TEMP TABLE bs_p AS
SELECT issuer_cik, max(period_end) AS p FROM ff WHERE concept = 'Assets' AND period_start IS NULL GROUP BY 1;

-- instant facts pivoted per (cik, period_end), for periods up to 200 days before P
CREATE OR REPLACE TEMP TABLE inst AS
SELECT f.issuer_cik, f.period_end,
  max(value) FILTER (concept = 'Assets') AS assets,
  max(value) FILTER (concept = 'AssetsCurrent') AS assets_cur,
  max(value) FILTER (concept = 'Liabilities') AS liab,
  max(value) FILTER (concept = 'LiabilitiesCurrent') AS liab_cur,
  max(value) FILTER (concept = 'LiabilitiesAndStockholdersEquity') AS liab_eq,
  max(value) FILTER (concept = 'StockholdersEquity') AS equity,
  max(value) FILTER (concept = 'StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest') AS equity_nci,
  max(value) FILTER (concept = 'RetainedEarningsAccumulatedDeficit') AS re,
  coalesce(max(value) FILTER (concept = 'CashAndCashEquivalentsAtCarryingValue'),
           max(value) FILTER (concept = 'CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents')) AS cash,
  greatest(max(value) FILTER (concept = 'ShortTermInvestments'),
           max(value) FILTER (concept = 'MarketableSecuritiesCurrent'),
           max(value) FILTER (concept = 'AvailableForSaleSecuritiesDebtSecuritiesCurrent')) AS sti,
  max(value) FILTER (concept = 'OperatingLeaseLiability') AS op_lease,
  max(value) FILTER (concept = 'FinanceLeaseLiability') AS fin_lease,
  max(value) FILTER (concept = 'LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths') AS due_12m,
  -- debt totals, one per tagging style (each a complete total on its own)
  max(value) FILTER (concept = 'DebtLongtermAndShorttermCombinedAmount') AS d_combined,
  max(value) FILTER (concept = 'LongTermDebt') AS ltd,
  max(value) FILTER (concept = 'ShortTermBorrowings') AS stb,
  max(value) FILTER (concept = 'CommercialPaper') AS cp,
  max(value) FILTER (concept = 'LongTermDebtNoncurrent') AS ltd_nc,
  coalesce(max(value) FILTER (concept = 'LongTermDebtCurrent'), max(value) FILTER (concept = 'DebtCurrent')) AS ltd_c,
  coalesce(max(value) FILTER (concept = 'DebtAndCapitalLeaseObligations'),
           max(value) FILTER (concept = 'LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities'),
           max(value) FILTER (concept = 'LongTermDebtAndCapitalLeaseObligations')
             + coalesce(max(value) FILTER (concept = 'LongTermDebtAndCapitalLeaseObligationsCurrent'), 0)) AS d_dcl,
  coalesce(max(value) FILTER (concept = 'ConvertibleDebt'),
           max(value) FILTER (concept = 'ConvertibleDebtNoncurrent')
             + coalesce(max(value) FILTER (concept = 'ConvertibleDebtCurrent'), 0),
           max(value) FILTER (concept = 'ConvertibleLongTermNotesPayable'),
           max(value) FILTER (concept = 'ConvertibleNotesPayable')) AS d_conv,
  coalesce(max(value) FILTER (concept = 'LongTermNotesAndLoans'), max(value) FILTER (concept = 'LongTermNotesPayable')) AS notes_lt,
  max(value) FILTER (concept = 'NotesPayableCurrent') AS notes_c,
  max(value) FILTER (concept = 'LoansPayableCurrent') AS loans_c,
  nullif(coalesce(max(value) FILTER (concept = 'SeniorNotes'), 0) + coalesce(max(value) FILTER (concept = 'SecuredDebt'), 0)
       + coalesce(max(value) FILTER (concept = 'UnsecuredDebt'), 0) + coalesce(max(value) FILTER (concept = 'LineOfCredit'), 0)
       + coalesce(max(value) FILTER (concept = 'SeniorLongTermNotes'), 0), 0) AS d_reit,
  max(value) FILTER (concept = 'DebtInstrumentCarryingAmount') AS d_instr
FROM ff f JOIN bs_p b ON b.issuer_cik = f.issuer_cik
WHERE f.period_start IS NULL AND f.period_end BETWEEN b.p - 200 AND b.p
GROUP BY 1, 2;

-- every debt definition per period; incl_leases says whether finance leases are already inside it
CREATE OR REPLACE TEMP TABLE debt_defs AS
SELECT issuer_cik, period_end, def, total, incl_leases FROM (
  SELECT issuer_cik, period_end, 'combined' AS def, d_combined AS total, false AS incl_leases FROM inst
  UNION ALL SELECT issuer_cik, period_end, 'ltd', ltd + coalesce(stb, 0) + coalesce(cp, 0), false FROM inst
  UNION ALL SELECT issuer_cik, period_end, 'ltd_parts', ltd_nc + coalesce(ltd_c, 0) + coalesce(stb, 0) + coalesce(cp, 0), false FROM inst
  UNION ALL SELECT issuer_cik, period_end, 'debt_and_leases', d_dcl + coalesce(stb, 0), true FROM inst
  UNION ALL SELECT issuer_cik, period_end, 'notes',
         CASE WHEN coalesce(notes_lt, notes_c, loans_c) IS NOT NULL
              THEN coalesce(notes_lt, 0) + coalesce(notes_c, 0) + coalesce(loans_c, 0) + coalesce(stb, 0) + coalesce(cp, 0) END, false FROM inst
  UNION ALL SELECT issuer_cik, period_end, 'reit_notes', d_reit, false FROM inst
  UNION ALL SELECT issuer_cik, period_end, 'convertible', d_conv + coalesce(stb, 0), false FROM inst
  UNION ALL SELECT issuer_cik, period_end, 'instrument_carrying', d_instr, false FROM inst
) WHERE total IS NOT NULL;

-- chosen debt: each definition at its latest period within 200 days of P, then the largest (see PLAN variant 1)
CREATE OR REPLACE TEMP TABLE debt AS
WITH latest AS (
  SELECT * FROM debt_defs QUALIFY row_number() OVER (PARTITION BY issuer_cik, def ORDER BY period_end DESC) = 1
), pick AS (
  SELECT issuer_cik, arg_max(def, total) AS debt_def, arg_max(period_end, total) AS debt_asof,
         arg_max(incl_leases, total) AS incl_leases, max(total) AS debt_core,
         count(*) AS defs, min(total) AS debt_min_def
  FROM latest GROUP BY 1
)
SELECT pk.*, fl.fin_lease
FROM pick pk
LEFT JOIN (SELECT issuer_cik, arg_max(fin_lease, period_end) AS fin_lease FROM inst WHERE fin_lease IS NOT NULL GROUP BY 1) fl
  USING (issuer_cik);

-- balance sheet at P
CREATE OR REPLACE TEMP TABLE bs AS
SELECT b.issuer_cik, b.p, i.assets, i.assets_cur, i.liab_cur, i.re, i.cash, i.sti, i.op_lease, i.fin_lease AS fin_lease_p,
       coalesce(i.equity, i.equity_nci) AS equity,
       coalesce(i.liab, i.liab_eq - coalesce(i.equity_nci, i.equity)) AS liab,
       (SELECT arg_max(due_12m, period_end) FROM inst d WHERE d.issuer_cik = b.issuer_cik AND d.due_12m IS NOT NULL) AS due_12m,
       coalesce(i.ltd_c, 0) + coalesce(i.stb, 0) + coalesce(i.cp, 0) + coalesce(i.notes_c, 0) + coalesce(i.loans_c, 0) AS debt_current
FROM bs_p b JOIN inst i ON i.issuer_cik = b.issuer_cik AND i.period_end = b.p;

-- flows: the longest duration (<= 380 days) ending within 7 days of P, annualized later; operating income's own
-- durations first (some 10-Qs also tag trailing-twelve-month cash flows that have no income statement)
CREATE OR REPLACE TEMP TABLE dur AS
SELECT f.issuer_cik,
       arg_max(f.period_start, ((f.concept = 'OperatingIncomeLoss')::INT * 1000) + (f.period_end - f.period_start)) AS d_start,
       arg_max(f.period_end, ((f.concept = 'OperatingIncomeLoss')::INT * 1000) + (f.period_end - f.period_start)) AS d_end
FROM ff f JOIN bs_p b USING (issuer_cik)
WHERE f.period_start IS NOT NULL AND f.period_end BETWEEN b.p - 7 AND b.p + 7
  AND f.period_end - f.period_start BETWEEN 80 AND 380
  AND f.concept IN ('OperatingIncomeLoss', 'Revenues', 'RevenueFromContractWithCustomerExcludingAssessedTax',
                    'NetCashProvidedByUsedInOperatingActivities')
GROUP BY 1;

CREATE OR REPLACE TEMP TABLE flows AS
WITH w AS (
  SELECT f.*, d.d_start, d.d_end,
         CASE WHEN abs(f.period_end - d.d_end) <= 7 AND abs(f.period_start - d.d_start) <= 7 THEN 'cur'
              WHEN abs(f.period_end - (d.d_end - 365)) <= 10 AND abs(f.period_start - (d.d_start - 365)) <= 10 THEN 'prior' END AS w
  FROM ff f JOIN dur d USING (issuer_cik) WHERE f.period_start IS NOT NULL
)
SELECT issuer_cik, any_value(d_start) AS d_start, any_value(d_end) AS d_end,
  any_value(d_end - d_start) AS days,
  greatest(max(value) FILTER (w = 'cur' AND concept = 'Revenues'),
           max(value) FILTER (w = 'cur' AND concept = 'RevenueFromContractWithCustomerExcludingAssessedTax'),
           max(value) FILTER (w = 'cur' AND concept = 'RevenueFromContractWithCustomerIncludingAssessedTax')) AS revenue,
  greatest(max(value) FILTER (w = 'prior' AND concept = 'Revenues'),
           max(value) FILTER (w = 'prior' AND concept = 'RevenueFromContractWithCustomerExcludingAssessedTax'),
           max(value) FILTER (w = 'prior' AND concept = 'RevenueFromContractWithCustomerIncludingAssessedTax')) AS revenue_prior,
  max(value) FILTER (w = 'cur' AND concept = 'OperatingIncomeLoss') AS op_inc,
  coalesce(max(value) FILTER (w = 'cur' AND concept = 'IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest'),
           max(value) FILTER (w = 'cur' AND concept = 'IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments')) AS pretax,
  coalesce(max(value) FILTER (w = 'cur' AND concept = 'DepreciationDepletionAndAmortization'),
           max(value) FILTER (w = 'cur' AND concept = 'DepreciationAmortizationAndAccretionNet'),
           max(value) FILTER (w = 'cur' AND concept = 'DepreciationAndAmortization'),
           max(value) FILTER (w = 'cur' AND concept = 'Depreciation')) AS da,
  coalesce(max(value) FILTER (w = 'cur' AND concept = 'InterestExpense'),
           max(value) FILTER (w = 'cur' AND concept = 'InterestExpenseNonoperating'),
           max(value) FILTER (w = 'cur' AND concept = 'InterestExpenseDebt'),
           max(value) FILTER (w = 'cur' AND concept = 'InterestAndDebtExpense')) AS interest,
  max(value) FILTER (w = 'cur' AND concept = 'InterestPaidNet') AS interest_paid,
  coalesce(max(value) FILTER (w = 'cur' AND concept = 'NetCashProvidedByUsedInOperatingActivities'),
           max(value) FILTER (w = 'cur' AND concept = 'NetCashProvidedByUsedInOperatingActivitiesContinuingOperations')) AS ocf,
  greatest(max(value) FILTER (w = 'cur' AND concept = 'PaymentsToAcquirePropertyPlantAndEquipment'),
           max(value) FILTER (w = 'cur' AND concept = 'PaymentsToAcquireProductiveAssets'),
           max(value) FILTER (w = 'cur' AND concept = 'PaymentsForCapitalImprovements')) AS capex
FROM w WHERE w IS NOT NULL GROUP BY 1;

-- descriptive only: the latest 3-month interest expense ending within 7 days of P
CREATE OR REPLACE TEMP TABLE q_int AS
SELECT f.issuer_cik, max(f.value) AS interest_q
FROM ff f JOIN bs_p b USING (issuer_cik)
WHERE f.period_start IS NOT NULL AND f.period_end BETWEEN b.p - 7 AND b.p + 7
  AND f.period_end - f.period_start BETWEEN 80 AND 100
  AND f.concept IN ('InterestExpense', 'InterestExpenseNonoperating', 'InterestExpenseDebt', 'InterestAndDebtExpense')
GROUP BY 1;

-- quarterly debt history since 2024 (context): the largest definition at each period end
CREATE OR REPLACE TEMP TABLE debt_hist AS
WITH d AS (
  SELECT f.issuer_cik, f.period_end,
    greatest(max(value) FILTER (concept = 'DebtLongtermAndShorttermCombinedAmount'),
             max(value) FILTER (concept = 'LongTermDebt'),
             max(value) FILTER (concept = 'LongTermDebtNoncurrent') + coalesce(max(value) FILTER (concept = 'LongTermDebtCurrent'), 0),
             max(value) FILTER (concept = 'DebtAndCapitalLeaseObligations'),
             max(value) FILTER (concept = 'LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities'),
             coalesce(max(value) FILTER (concept = 'LongTermNotesAndLoans'), max(value) FILTER (concept = 'LongTermNotesPayable'))
               + coalesce(max(value) FILTER (concept = 'NotesPayableCurrent'), 0),
             max(value) FILTER (concept = 'ConvertibleDebt'),
             max(value) FILTER (concept = 'DebtInstrumentCarryingAmount')) AS debt
  FROM ff f WHERE f.period_start IS NULL AND f.period_end >= DATE '2024-01-01' GROUP BY 1, 2
)
SELECT uc.symbol, d.period_end, d.debt FROM d JOIN uc USING (issuer_cik) WHERE d.debt IS NOT NULL;

-- 8-K item 2.03 (creation of a direct financial obligation) filings in the 365 days to AS_OF
CREATE OR REPLACE TEMP TABLE ev203 AS
SELECT f.issuer_cik, count(*) AS n_203, max(f.filing_date) AS last_203
FROM lake.silver.sec_filings f JOIN lake.silver.sec_filing_items i USING (accession_number)
WHERE f.issuer_cik IN (SELECT issuer_cik FROM uc) AND f.form IN ('8-K', '8-K/A')
  AND i.items LIKE '%2.03%' AND f.filing_date BETWEEN DATE '{AS_OF}' - 365 AND DATE '{AS_OF}'
GROUP BY 1;

-- the 5 sessions ending AS_OF and ending AGO
CREATE OR REPLACE TEMP TABLE win AS
SELECT trade_date, 'now' AS w FROM lake.sessions WHERE trade_date <= DATE '{AS_OF}' ORDER BY trade_date DESC LIMIT 5;
INSERT INTO win SELECT trade_date, 'ago' FROM (SELECT trade_date FROM lake.sessions WHERE trade_date <= DATE '{AGO}' ORDER BY trade_date DESC LIMIT 5);

CREATE OR REPLACE TEMP TABLE ivm AS
SELECT i.ticker AS symbol,
       median(i.iv30) FILTER (w.w = 'now') AS iv30, median(i.iv30) FILTER (w.w = 'ago') AS iv30_ago,
       (SELECT iv_rank_252 FROM lake.iv_rank_daily r WHERE r.ticker = i.ticker AND r.trade_date <= DATE '{AS_OF}'
        ORDER BY r.trade_date DESC LIMIT 1) AS iv_rank
FROM lake.iv_daily i JOIN win w USING (trade_date)
WHERE i.ticker IN (SELECT symbol FROM uni) GROUP BY 1;

CREATE OR REPLACE TEMP TABLE rv AS
SELECT symbol, stddev_samp(return_tr_clean) * sqrt(252) AS rv252, count(*) AS rv_n
FROM lake.prices_adjusted
WHERE symbol IN (SELECT symbol FROM uni) AND traded
  AND trade_date > (SELECT trade_date FROM lake.sessions WHERE trade_date <= DATE '{AS_OF}' ORDER BY trade_date DESC LIMIT 1 OFFSET 252)
  AND trade_date <= DATE '{AS_OF}'
GROUP BY 1;

-- greeks for the universe in both windows (puts only)
CREATE OR REPLACE TEMP TABLE g AS
SELECT o.ticker AS symbol, o.trade_date, w.w, o.expiration, o.strike, o.dte, o.spot, o.r, o.q, o.iv, o.delta
FROM lake.option_greeks_daily o JOIN win w USING (trade_date)
WHERE o.ticker IN (SELECT symbol FROM uni) AND o.kind = 'P' AND o.iv IS NOT NULL AND o.dte BETWEEN 20 AND 450
  AND o.trade_date >= DATE '{AGO}' - 14;

-- 30-day skew: per session, the 20-45 DTE expiration nearest 30 days that has a put within 0.07 of both -0.25 and
-- -0.50 delta; skew = IV(nearest -0.25) - IV(nearest -0.50)
CREATE OR REPLACE TEMP TABLE skew AS
WITH c AS (
  SELECT symbol, trade_date, w, expiration, dte,
         arg_min(iv, abs(delta + 0.25)) AS iv25, min(abs(delta + 0.25)) AS e25,
         arg_min(iv, abs(delta + 0.50)) AS iv50, min(abs(delta + 0.50)) AS e50
  FROM g WHERE dte BETWEEN 20 AND 45 GROUP BY ALL
), pick AS (
  SELECT * FROM c WHERE e25 <= 0.07 AND e50 <= 0.07
  QUALIFY row_number() OVER (PARTITION BY symbol, trade_date ORDER BY abs(dte - 30), expiration) = 1
)
SELECT symbol, median(iv25 - iv50) FILTER (w = 'now') AS skew30, median(iv25 - iv50) FILTER (w = 'ago') AS skew30_ago,
       median(iv50) FILTER (w = 'now') AS atm_put_iv, count(*) FILTER (w = 'now') AS skew_days
FROM pick GROUP BY 1;

-- long-dated tail: per session, the longest 180-450 DTE expiration with a traded put struck 0.4-0.6 x spot; the
-- strike nearest half of spot; d2 for P(S_T < K) (report.py takes Phi(-d2) and annualizes it)
CREATE OR REPLACE TEMP TABLE tail AS
WITH c AS (
  SELECT * FROM g WHERE w = 'now' AND dte BETWEEN 180 AND 450 AND strike BETWEEN 0.4 * spot AND 0.6 * spot
  QUALIFY row_number() OVER (PARTITION BY symbol, trade_date ORDER BY expiration DESC, abs(strike / spot - 0.5)) = 1
)
SELECT symbol, median(dte) AS tail_dte, median(strike / spot) AS tail_k,
       median((ln(spot / strike) + (r - q - iv * iv / 2) * (dte / 365.0)) / (iv * sqrt(dte / 365.0))) AS tail_d2,
       median(iv) AS tail_iv, count(*) AS tail_days
FROM c GROUP BY 1;

-- put/call volume: last 20 sessions vs the daily ratio's median over the 252 sessions before them
CREATE OR REPLACE TEMP TABLE pc AS
WITH s AS (
  SELECT trade_date, row_number() OVER (ORDER BY trade_date DESC) AS k FROM lake.sessions WHERE trade_date <= DATE '{AS_OF}'
  ORDER BY trade_date DESC LIMIT 272
), d AS (
  SELECT v.ticker AS symbol, v.trade_date, s.k, sum(volume) FILTER (kind = 'P') AS pv, sum(volume) FILTER (kind = 'C') AS cv
  FROM lake.option_volume_daily v JOIN s USING (trade_date) WHERE v.ticker IN (SELECT symbol FROM uni) GROUP BY ALL
)
SELECT symbol, sum(pv) FILTER (k <= 20) / nullif(sum(cv) FILTER (k <= 20), 0) AS pc20,
       median(pv / nullif(cv, 0)) FILTER (k > 20) AS pc_med_1y
FROM d GROUP BY 1;

CREATE OR REPLACE TEMP TABLE r1y AS
SELECT r_1y FROM lake.rates_daily WHERE trade_date <= DATE '{AS_OF}' ORDER BY trade_date DESC LIMIT 1;

CREATE OR REPLACE TEMP TABLE results AS
SELECT uc.symbol, uc.grp, uc.issuer_cik, uc.market_cap, uc.close,
       bs.p, bs.assets, bs.assets_cur, bs.liab_cur, bs.liab, bs.equity, bs.re, bs.cash, bs.sti, bs.op_lease, bs.due_12m,
       bs.debt_current,
       d.debt_def, d.debt_asof, d.debt_core, d.debt_min_def, d.defs, d.incl_leases, d.fin_lease,
       f.d_start, f.d_end, f.days, f.revenue, f.revenue_prior, f.op_inc, f.pretax, f.da, f.interest, f.interest_paid,
       f.ocf, f.capex, qi.interest_q,
       e.n_203, e.last_203,
       ivm.iv30, ivm.iv30_ago, ivm.iv_rank, rv.rv252,
       sk.skew30, sk.skew30_ago, sk.atm_put_iv, sk.skew_days,
       t.tail_dte, t.tail_k, t.tail_d2, t.tail_iv, t.tail_days,
       pc.pc20, pc.pc_med_1y, (SELECT r_1y FROM r1y) AS r_1y
FROM uc
LEFT JOIN bs USING (issuer_cik) LEFT JOIN debt d USING (issuer_cik) LEFT JOIN flows f USING (issuer_cik)
LEFT JOIN q_int qi USING (issuer_cik) LEFT JOIN ev203 e USING (issuer_cik)
LEFT JOIN ivm USING (symbol) LEFT JOIN rv USING (symbol) LEFT JOIN skew sk USING (symbol)
LEFT JOIN tail t USING (symbol) LEFT JOIN pc USING (symbol);
