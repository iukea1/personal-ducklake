# Covered calls on dividend stocks vs just holding them (2024-02..2026-12)

**Question.** Did selling a monthly covered call (|delta| nearest 0.30, expiration nearest 30 DTE) on a dividend stock
beat simply holding the same stock with its dividends, on total return and on risk-adjusted return?

**Decision it feeds.** The Ledgerlight blog framing for covered-call / wheel sellers who hold dividend stocks, and
whether Ledgerlight shows a "vs just holding" line on covered-call trade chains (build it if CC beat hold for fewer
than half the HOLDOUT stocks or the median gap is >= 1 pp a year).

**Verdict: covered calls did not beat holding; they matched it at best and trailed it on S&P 500 stocks, with a
smoother ride but no better risk-adjusted return.** Rolling the 0.30-delta monthly call, CC beat hold on total return
for 47% of non-S&P 500 dividend stocks (median gap −0.6 pp a year: inside the "matched" band) and 39% of S&P 500
stocks (−1.7 pp a year: "trailed"). The two universes disagree, so the plan's rule takes the weaker statement,
"matched to trailed, never beat". Volatility fell by about a quarter (median 28.5% → 21.5% on S&P 500 stocks) and
drawdowns were shallower, but sharpe_excess was a coin flip (CC better for 50-53% of stocks, median difference
~0). **Build the "vs just holding" line: yes** (CC beat hold for under half the HOLDOUT stocks).

The plan, fixed before any outcome query, is in [PLAN.md](PLAN.md).

## Headline: a continuous monthly covered call per stock (rolling chain, 0.30 delta / ~30 DTE)

Per ticker over its own span (median 2.7-2.8 years for S&P 500 stocks, 2.0-2.7 for others); stocks with at least
1 year and calls on >= 50% of the days. CAGR, volatility and drawdown in %; gap = CC CAGR − hold CAGR in pp a year.

| universe | type | tickers | CC beat hold (total return) | median gap | mean gap | median CAGR CC / hold | CC beat hold (sharpe_excess) | median sharpe_excess CC / hold | median vol CC / hold | median max DD CC / hold |
|---|---|---|---|---|---|---|---|---|---|---|
| HOLDOUT (non-S&P 500) | stocks | 230 | 47.4% | −0.61 | −1.71 | 10.6 / 10.2 | 53.5% | 0.36 / 0.34 | 31.6 / 40.1 | −34.8 / −41.8 |
| HOLDOUT | ETFs | 222 | 45.5% | −0.56 | −0.81 | 8.0 / 9.8 | 50.0% | 0.35 / 0.43 | 27.5 / 37.4 | −31.5 / −34.9 |
| TRAIN (S&P 500) | stocks | 322 | 38.8% | −1.74 | −3.17 | 10.3 / 11.9 | 49.7% | 0.36 / 0.40 | 21.5 / 28.5 | −24.9 / −29.2 |

(HOLDOUT "other" security type 5 tickers, TRAIN "other" 6, and 14 tickers that were S&P 500 members for part of the
span are in the report only.) Equal-weight mean CAGR across S&P 500 stocks: CC 10.6% vs hold 13.8%.

**It depends on how the stock did** (gap by tercile of the stock's own hold CAGR, stocks):

| universe | stock's hold CAGR tercile | median hold CAGR | median gap pp/yr | CC beat hold |
|---|---|---|---|---|
| S&P 500 | bottom third | −3.2% | +2.6 | 68% |
| S&P 500 | middle third | 12.0% | −1.1 | 40% |
| S&P 500 | top third | 30.9% | −8.3 | 8% |
| non-S&P 500 | bottom third | −9.0% | +5.9 | 78% |
| non-S&P 500 | middle third | 10.2% | −0.2 | 45% |
| non-S&P 500 | top third | 34.6% | −7.4 | 19% |

## Per cycle (each weekly entry's call held to expiry; overlapping cycles)

CC return = (min(S_T, K) − S_0 + premium net + dividends) / S_0; hold = (S_T − S_0 + dividends) / S_0; diff = CC −
hold = (premium net − max(S_T − K, 0)) / S_0, in pp of the entry price. t clustered by entry month (33 months).

| universe | type | cycles | mean CC / hold | mean diff | median diff | t | CC ahead |
|---|---|---|---|---|---|---|---|
| HOLDOUT | stocks | 18,286 | 0.62% / 0.86% | −0.24 | +1.72 | −0.96 | 77.7% |
| HOLDOUT | ETFs | 18,055 | 0.14% / 0.44% | −0.30 | +1.20 | −0.88 | 77.0% |
| TRAIN | stocks | 32,512 | 0.97% / 1.38% | −0.40 | +1.20 | −2.13 | 75.1% |

The covered call came out ahead in three cycles of four, by about the premium, and lost in the fourth by more: the
typical cycle favours CC, the average doesn't. S&P 500 stocks: 30.6% of calls ended in the money; net premium 1.60%
of spot per ~31-day cycle; when called away the upside given up averaged 6.6% of spot (non-S&P: 27.2%, 2.24%, 9.1%).

**What the stock did over the cycle** (stocks, mean diff in pp; CC ahead share):

| stock over the cycle | S&P 500 mean diff | CC ahead | non-S&P mean diff | CC ahead | share of S&P cycles |
|---|---|---|---|---|---|
| down > 5% | +1.71 | 100% | +2.43 | 100% | 24% |
| down 0-5% | +1.46 | 100% | +1.97 | 100% | 22% |
| up 0-5% | +1.35 | 97% | +1.89 | 99% | 23% |
| up 5-10% | −0.52 | 44% | +0.84 | 70% | 15% |
| up > 10% | −8.38 | 5% | −8.29 | 15% | 16% |

**Market regime** (SPY total return over the same dates; stocks):

| SPY over the cycle | S&P 500 mean diff | CC ahead | non-S&P mean diff | CC ahead |
|---|---|---|---|---|
| down > 2% | +0.68 | 87% | +1.14 | 88% |
| flat ±2% | −0.16 | 77% | +0.21 | 81% |
| up > 2% | −1.09 | 69% | −1.31 | 70% |

## Named tickers (rolling chain, 0.30 delta / ~30 DTE; Feb 2024 to Nov 2026 unless noted)

| ticker | years | calls | called away | CC total return | hold total return | gap pp/yr | vol CC / hold | sharpe_excess CC / hold | max DD CC / hold |
|---|---|---|---|---|---|---|---|---|---|
| KO | 2.7 | 29 | 41% | 41.8% | 69.5% | −7.7 | 10.0 / 17.0 | 0.89 / 0.96 | −10.0 / −14.6 |
| JNJ | 2.8 | 29 | 38% | 48.3% | 91.5% | −11.3 | 12.4 / 19.5 | 0.86 / 1.08 | −11.1 / −13.3 |
| PG | 2.7 | 27 | 26% | 12.8% | 9.5% | +1.2 | 14.0 / 17.2 | 0.07 / 0.02 | −15.8 / −18.4 |
| XOM | 2.8 | 29 | 31% | 60.3% | 73.4% | −3.4 | 17.0 / 23.6 | 0.82 / 0.76 | −11.9 / −15.6 |
| MSFT | 2.8 | 29 | 31% | 25.9% | 31.9% | −1.8 | 17.8 / 26.2 | 0.31 / 0.33 | −23.3 / −30.2 |
| AAPL | 2.8 | 29 | 45% | 70.8% | 92.3% | −5.3 | 19.6 / 24.3 | 0.86 / 0.91 | −20.8 / −20.7 |
| JPM | 2.8 | 29 | 45% | 82.6% | 110.1% | −6.5 | 15.4 / 20.6 | 1.21 / 1.19 | −12.6 / −14.8 |
| O | 2.7 | 17 | 35% | 23.2% | 23.4% | −0.1 | 14.3 / 16.4 | 0.30 / 0.29 | −15.9 / −16.6 |
| T | 2.8 | 29 | 38% | 27.8% | 39.5% | −3.5 | 16.8 / 22.6 | 0.35 / 0.45 | −19.3 / −22.4 |
| VZ | 2.8 | 29 | 38% | 30.2% | 34.0% | −1.2 | 17.0 / 22.1 | 0.38 / 0.39 | −14.9 / −16.1 |
| SPY | 2.8 | 29 | 41% | 55.7% | 58.2% | −0.7 | 8.8 / 11.0 | 1.37 / 1.16 | −6.4 / −8.0 |

CC trailed for 9 of 10 named stocks (PG the exception; O even, calls on only 61% of its days). SPY is the control:
−0.7 pp a year, with a higher sharpe_excess (1.37 vs 1.16).

## Secondary cells and sensitivities (stocks, rolling; descriptive, not part of the verdict)

| variant | S&P 500: CC beat / median gap | non-S&P: CC beat / median gap | S&P 500 CC beat sharpe_excess |
|---|---|---|---|
| primary 0.30Δ / 30 DTE | 38.8% / −1.74 | 47.4% / −0.61 | 49.7% |
| 0.15Δ / 30 DTE | 48.6% / −0.29 | 61.0% / +1.22 | 58.5% |
| 0.30Δ / 45 DTE | 47.3% / −0.55 | 57.6% / +2.25 | 60.0% |
| 0.15Δ / 45 DTE | 54.4% / +0.37 | 57.3% / +1.38 | 67.9% |
| primary, no haircut (fill at bar close) | 41.3% / −1.31 | 50.0% / +0.09 | 55.0% |
| primary, raw `close_tr` instead of `return_tr_clean` | 38.8% / −1.74 | 47.8% / −0.43 | 49.7% |

Per cycle, early assignment when the exdiv at-risk condition held (2.2-3.1% of cycles): mean diff −0.42 pp (S&P
500 stocks, from −0.40) and −0.26 (non-S&P, from −0.24). All four per-cycle cells had a negative mean diff (−0.07 to
−0.50 pp) and a positive median.

Readings: farther out of the money (0.15Δ) or longer (45 DTE) calls gave up less and came closer to holding, on the
non-S&P names a little ahead; these cells were not chosen in advance as the verdict cell and the window is one bull
market, so treat them as a hint for a follow-up study, not a recommendation.

## Method

- Trade harness = `research/exdiv_assignment/build.sql`: weekly entries (first session of each ISO week)
  2024-02-05..2026-10-26, expiries <= 2026-12-03; dividend payers with spot >= $10; expiration nearest the target DTE
  with >= 5 priced calls (within 0.7x-1.5x), call with delta nearest the target (within 0.10) from gold
  `option_greeks_daily`; sold at 0.97 x bar close − $0.65 per contract; held to expiry and settled against the raw
  close of the last session <= expiration. Splits in life dropped (per cycle) or treated as stock-only (rolling).
- Universes: TRAIN = S&P 500 members on the entry date (`sp500_membership`), HOLDOUT = non-members (the exdiv
  study's universes; HOLDOUT measured once for this outcome). Rolling tickers: TRAIN if a member on >= 50% of their
  call entries, HOLDOUT if never. Stocks vs ETFs from `security_master.quote_type`.
- Rolling chain per ticker: from its first pick, sell the pick at each weekly entry, hold to expiry, hold the stock
  alone until the next weekly entry, repeat; weeks without a pick are stock-only. Called away = shares re-bought at
  the expiry close. Both legs use the same `prices_adjusted.return_tr_clean` total return (dividends reinvested); CC
  adds (premium − max(S_T − K, 0)) / S_0 per cycle. Hold covers the same dates. Volatility, sharpe_excess (net of the
  1M T-bill, `rates_daily.r_1m` at period start) and max drawdown are measured on period returns (one period = one
  call cycle or one stock-only gap), annualised by periods per year.
- Lake snapshot 69,570 (2026-12-08 03:05 UTC) for the run and the confirmation rerun.

## Variant count

Per cycle: 4 cells x 2 universes, verdict on the pre-named 0.30 / 30 cell. Rolling: 4 cells, verdict on the same
cell. Three pre-planned sensitivities (no haircut, early assignment, raw close_tr). Runs: one full run, one headline
rerun (identical, same snapshot), plus one read-only diagnostic listing KO's cycles to check the pipeline (no new
variant). No bug-fix reruns, no post-hoc cells.

## Caveats

- One window, 2024-02..2026-12, a strong bull market (SPY +58% total, ~18% a year; 16% of S&P 500 cycles saw the
  stock rise > 10%). Covered calls give up the big up-moves. Within the window they came out ahead on cycles when SPY
  fell > 2% (+0.68 pp) and trailed slightly when it was flat (−0.16 pp); a long falling market was not tested (bear
  market rallies are where calls get run over). The result is "in this market", not "always".
- Bar-close fills likely favour CC: single-stock 0.30-delta call spreads often exceed the 3% haircut, so the true gap
  is probably wider.
- Terciles are cut on realised hold CAGR: they restate the payoff after the fact, not a selection rule.
- Fills are last-trade bar closes, not bid/ask quotes; the 3% haircut is a rough spread allowance. Some picks rest on
  stale or odd prints (delta fitted from the last trade).
- No early assignment in the primary (sensitivity shows it barely matters on average); no taxes (assignment can
  realise gains, which hurts CC in a taxable account); no stock commissions on re-buys; no interest on premium.
- Volatility and drawdown are sampled at period ends (about monthly), so both legs' intra-month swings are understated.
- Survivorship is partial: chains end at delisting or the last expiry; stocks with too short a span or too few calls
  (HOLDOUT: 230 of 560 stocks kept) are excluded.
- Data terms: Alpaca-derived; publish aggregate and ticker-level figures only, no per-contract rows.

## Rerun

```bash
.venv/bin/python research/covered_call_vs_hold/report.py              # full report, ~2 min, read-only
.venv/bin/python research/covered_call_vs_hold/report.py --headline   # primary cell: per cycle, rolling, verdict, named tickers
```

`--as-of` (default 2026-12-03) caps expiries; `--memory` (default 4GB). Heavy runs:
`systemd-run --user --scope --slice=stocklake-cap.slice -q nice -n 10 .venv/bin/python ...`. `report.py` reuses
the SQL runner in `research/premium_iv_filters/report.py`.
