# How bond-market stress moves AI stocks

Study of 2026-12-06, data through the 2026-12-03 session. Plan (written before any return was computed, with the
variant log): [PLAN.md](PLAN.md). Index row: `docs/RESEARCH.md`. Companion study: `research/ai_infra_credit`.

## Rerun

```bash
.venv/bin/python research/bond_stress_ai/report.py                 # every table (~10 s), writes betas.csv
.venv/bin/python research/bond_stress_ai/report.py --train-only    # Part A + Part B on TRAIN only
```

Read-only through the DuckDB Python SDK (`research/_lake.py`). `build.sql` builds the weekly returns and factors as
TEMP tables; every aggregation is SQL; numpy fits only the 3-factor OLS, the Newey-West t and the permutation test.

## Verdict

- **AI stocks fall hard when credit cracks, but by about what their market beta says.** In the four worst
  credit-stress weeks of 2023-26 (HY bonds 2.3% behind duration-matched Treasuries on average) SPY fell 6.1% and the
  equal-weight AI basket 11.4%. With a weekly market beta of 2.3, that is no worse than beta predicts: the AI
  basket's credit beta beyond the market is +0.74 (t +1.4), the wrong sign for H1 (not shown).
- **Levered AI names take the worst of it, but not significantly so beyond beta.** The `high`-flag names (CoreWeave
  and the miners turned AI hosts, TLN) fell 14.1% in those weeks (8.0 pts worse than SPY) against 10.7% for the
  cash-rich names, and the miners turned hosts 16.0%. Their credit beta beyond the market is 1.0 point lower than the
  cash-rich names' (+0.17 vs +1.19), one-sided permutation p = 0.076: H2 not shown at the 0.05 bar. Their market
  beta is also higher (2.68 vs 2.30), which carries most of the extra loss.
- **Rates matter mainly for the data-center REITs:** EQIX and DLR lose about 0.6% per +10 bp on the 10-year (t −3.7
  in 2023-26, −5.4 in 2016-22). Cash-rich AI hardware moved *up* with yields (+0.66% per +10 bp, t +3.2): rising
  yields came with risk-on weeks in 2023-26.
- **Credit stress does not predict the next month.** After weeks when 4-week HY stress was above its TRAIN 80th
  percentile, the AI basket beat SPY by −0.17 pts (TRAIN 2016-22, NW t −0.27) and +1.20 pts (HOLDOUT 2023-26, t +0.39)
  over the next 4 weeks: **drop** the guard-rail idea. The 13-week context cell after stress in 2023-26 is +23.8 pts
  (t +3.1): AI rebounded hard after each credit scare, but from about 4 clustered episodes, and a context cell
  cannot pass a bar.
- **Decisions:** (1) no bond-stress guard rail for short puts on AI names; (2) size levered AI names for their market
  beta (2.5-3.5 weekly), which is where the credit-stress loss shows up; (3) the Market-page panel is descriptive.

## Stress weeks: group return minus SPY (top 5% of weekly HY stress, 2016-2026)

| Window | Weeks | HY stress | SPY | All AI | Levered (`high`) | Miners → AI hosts | Hardware | Hyperscalers | Power |
|---|---|---|---|---|---|---|---|---|---|
| 2023-26 | 4 | 2.34% | −6.07% | −11.41% | −14.09% | −16.01% | −12.91% | −6.55% | −10.49% |
| 2016-22 | 25 (8 for levered/hosts) | 2.87% | −3.54% | −4.76% | −15.22% | −12.90% | −4.75% | −3.21% | −5.66% |

The 2023-26 stress weeks: 2025-04-04 (tariff week: HY stress 3.05%, SPY −9.1%, all AI −12.1%), 2023-03-10 (SVB:
2.85%, −4.5%, −5.7%), 2026-11-20 (1.69%, −8.6%, −19.2%: CoreWeave −25.6%, NVIDIA −22.9%, IREN −35.0%), 2024-08-02
(1.79%, −2.1%, −8.6%). Since 2026-10-30 the HY stress has fully reversed (net −0.02%).

## Factor betas, equal-weight groups (weekly OLS, HC1 t in brackets)

| Group | Window | Weeks | Market beta | Credit beta (% per 1% HY stress) | Rate beta (% per +10 bp) | R² |
|---|---|---|---|---|---|---|
| All AI | 2023-26 | 204 | 2.31 | +0.74 (+1.4) | +0.18 (+0.9) | 0.59 |
| All AI | 2016-22 | 364 | 1.23 | +0.01 (+0.1) | −0.07 (−0.7) | 0.76 |
| Levered (`high`) | 2023-26 | 204 | 2.51 | −1.34 (−0.7) | −0.77 (−1.1) | 0.24 |
| Cash-rich (`low`) | 2023-26 | 204 | 2.29 | +1.13 (+2.8) | +0.44 (+3.2) | 0.68 |
| Miners → AI hosts | 2023-26 | 204 | 2.70 | −0.98 (−0.5) | −0.88 (−1.4) | 0.26 |
| Neocloud | 2023-26 | 110 | 3.13 | +2.97 (+0.8) | +0.47 (+0.5) | 0.17 |
| Hyperscalers | 2023-26 | 204 | 1.59 | +1.01 (+2.9) | +0.11 (+0.8) | 0.61 |
| Hardware | 2023-26 | 204 | 2.71 | +1.56 (+2.9) | +0.66 (+3.2) | 0.62 |
| Power and cooling | 2023-26 | 204 | 1.97 | +0.37 (+0.6) | +0.31 (+1.3) | 0.34 |
| Data-center REITs | 2023-26 | 204 | 0.60 | −0.73 (−2.1) | −0.60 (−3.7) | 0.29 |

How to read the credit beta: it is the move *beyond* the market beta when HY bonds lag Treasuries by 1%. HY stress
and SPY move together (weekly correlation −0.76), so most of a stress week's damage is in the market term. A
positive credit beta (hardware, hyperscalers) means those names lost less than their market beta implied on
credit-stress weeks; a negative one (levered names, REITs) means more. Per-name betas: `betas.csv`.

## Part B: does credit stress predict the next weeks? (all-AI minus SPY)

| Signal | Window | Horizon | Stressed weeks | After stress | Otherwise | Difference | NW t | |
|---|---|---|---|---|---|---|---|---|
| HY stress (4 w) | TRAIN 2016-22 | 4 w | 73 | +0.74% | +0.91% | −0.17 | −0.27 | primary |
| HY stress (4 w) | HOLDOUT 2023-26 | 4 w | 17 | +4.77% | +3.57% | +1.20 | +0.39 | primary |
| HY stress (4 w) | HOLDOUT | 13 w | 15 | +36.2% | +12.4% | +23.8 | +3.09 | context |
| 10y change (4 w) | HOLDOUT | 4 w | 50 | +4.37% | +3.44% | +0.94 | +0.40 | context |

Thresholds from TRAIN only: 4-week HY stress 0.92%, 4-week 10-year change +17 bp.

## Method

- Weekly total returns (last session of each week to the next) compounded from `prices_adjusted.return_tr_clean`,
  weeks with ≥ 3 traded sessions. Credit stress C = −(HYG − 0.5 × IEF); rate shock = change in the 10-year par yield
  (`rates_daily`); market = SPY.
- Universe and flags from `ai_infra_credit` (36 names; `high` = ≥ 2 warning signs as of 2026-12-03, a point-in-time
  label applied to all history). NBIS counts from 2024-10-21 and WULF from 2024-01-02 (Yandex and a shell before).
- Equal-weight group portfolios of the names trading each week; OLS with White (HC1) errors; H2 by a 10,000-draw
  permutation of the flags; Part B as a regression on a stress dummy with Newey-West errors (lags = horizon).

## Caveats

- **Hypothesis signs fixed after seeing Part A** (PLAN variant 1): the plan table wrote "bC > 0" for what its words
  define as a negative beta. Under the table's literal signs H1 would also fail (t +1.4 < 2) and H2 would fail too
  (diff −1.02 < 0); no verdict changes with the reading.
- **Few stress episodes:** 4 top-5% weeks in 2023-26; the levered names have 204 weeks at most (CoreWeave 87,
  Galaxy 80). The miners turned hosts were bitcoin miners in 2021-23.
- **HY-minus-Treasury is a proxy:** no credit spread index, CDS or MOVE index in the lake (`docs/DATA_GAPS.md`).
  HYG's price includes its own liquidity and fund flows.
- **Flags are today's:** CoreWeave was not `high` in 2024; a point-in-time flag needs the issuer credit table.

## Variants

TRAIN-only run (Part A + Part B TRAIN), then one full run with the HOLDOUT read once, after the sign and NaN fixes
(PLAN variants 0-1). One definition per factor; 3 primary cells (H1, H2, Part B 4-week), 10 context cells.
