# AI-infrastructure growth names: default risk and what the options price

Study of 2026-12-06, snapshot as of the 2026-12-03 session. Plan (written before any metric was computed, with the
variant log): [PLAN.md](PLAN.md). Index row: `docs/RESEARCH.md`.

## Rerun

```bash
.venv/bin/python research/ai_infra_credit/report.py                                   # as of 2026-12-03, writes summary.csv
.venv/bin/python research/ai_infra_credit/report.py --as-of 2026-12-03 --ago 2026-09-03 --no-csv
```

Read-only and sandboxed (`research/_lake.py`), about 30 s. `build.sql` builds TEMP tables; `report.py` computes the
ratios, Merton distance to default, the flags and the rank test. `summary.csv` holds every metric per name.

## Verdict

- **The option market does price balance-sheet risk across these names** (pre-registered bar ρ ≥ 0.4, p < 0.05):
  Spearman ρ = 0.457 between a balance-sheet-only risk score (Altman Z'', net debt / EBITDA, EBITDA / interest)
  and an option-fear score (30-day put skew, 1-year tail probability, iv30), one-sided permutation p = 0.003, 33
  names with fresh filings.
- **`high` default-risk flag (≥ 2 of: Merton PD > 2%, Z'' < 1.1, EBITDA / interest < 2, net debt / EBITDA > 5):**
  CRWV, the seven bitcoin-miners-turned-AI-hosts with fresh filings (APLD, CIFR, CORZ, GLXY, HUT, IREN, WULF) and
  TLN; NBIS also hits two, on a stale (2025-12-31) filing. `elevated` (one hit): ORCL, DELL, HPE (Z'' only), OKLO
  (no interest tag, net cash: a false positive of the coverage rule) and DLR (stale).
- **Risk the options may under-price:** TLN is in the top balance-sheet-risk tercile (Z'' 0.09, net debt / EBITDA
  9.4x, EBITDA / interest 1.5x) and the bottom option-fear tercile (iv30 and tail near the hyperscalers'). VST
  joined it in run 1 and left in run 2 only because AMZN's corrected row moved the tercile cut: it is a borderline
  case, not a finding.
- **Fear without leverage:** SMCI (net cash, high skew and tail): the options price something other than default.
- **Decisions (as pre-registered):** (1) put-selling guardrail: exclude the `high` names from short puts or cap
  them; size `elevated` down. (2) Build the issuer credit gold table: yes, because the under-priced list is not
  empty (TLN), so option metrics alone don't cover credit.

## How the groups compare (mean scores, 0-1, higher = riskier / more fear)

| Group | Names | Balance-sheet score | Option-fear score |
|---|---|---|---|
| dc_host (miners turned AI hosts) | 7 | 0.85 | 0.81 |
| neocloud (CRWV) | 1 | 0.82 | 0.81 |
| dc_reit (EQIX) | 1 | 0.65 | 0.32 |
| power_cooling | 6 | 0.55 | 0.42 |
| hyperscaler | 5 | 0.42 | 0.25 |
| hardware | 13 | 0.32 | 0.50 |

## Balance sheet and default risk

USD bn. Flows are annualized from the latest YTD or fiscal-year filing; Merton PD is a 1-year risk-neutral default
probability with iv30 (or 252-day realized vol) as equity vol; Hits = **P**D > 2%, **Z**'' < 1.1, **C**overage < 2,
**L**everage > 5 (∞ = EBITDA ≤ 0 with net debt).

| Symbol | Group | Mkt cap | Rev growth | Debt | Cash | Net debt / EBITDA | EBITDA / interest | FCF / debt | Due 12 m / cash | Z'' | Merton PD (iv) | PD (rv) | 8-K 2.03 (1 y) | Hits | Flag |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| APLD | dc_host | 4.9 | 322.4% | 6.4 | 2.9 | ∞ | -0.3x | -125.6% | 0.0x | 1.23 | 16.5% | 19.6% | 5 | P.CL | high |
| BTDR | dc_host | 0.9 |  | 0.0 | 0.0 |  |  |  |  |  | 0.0% | 0.0% | 0 | .... | low (stale) |
| CIFR | dc_host | 3.4 | -47.4% | 6.0 | 0.7 | ∞ | -1.1x | -62.2% | 0.3x | 0.07 | 28.6% | 25.6% | 4 | PZCL | high |
| CORZ | dc_host | 4.1 | 114.1% | 4.4 | 0.8 | ∞ | -2.6x | -36.7% | 0.0x | -3.86 | 8.7% | 6.2% | 5 | PZCL | high |
| GLXY | dc_host | 3.0 | -46.7% | 7.0 | 4.5 | 11.9x | 1.1x | -9.8% | 0.1x | 2.17 | 27.0% | 22.7% | 1 | P.CL | high |
| HUT | dc_host | 7.7 | 48.0% | 7.7 | 0.2 | ∞ | -0.8x | -0.1% | 1.3x | 4.15 | 14.0% | 18.0% | 4 | P.CL | high |
| IREN | dc_host | 6.5 | -5.0% | 10.4 | 3.5 | ∞ | -0.5x | -62.1% | 0.3x | 0.60 | 25.1% | 24.4% | 3 | PZCL | high |
| WULF | dc_host | 6.5 | 16.9% | 3.2 | 1.6 | ∞ | -1.8x | -101.0% | 0.0x | -1.03 | 5.5% | 5.2% | 3 | PZCL | high |
| DLR | dc_reit | 60.2 | 16.2% | 18.3 | 2.4 | 5.1x | 6.6x | 11.9% | 0.0x |  | 0.0% | 0.0% | 4 | ...L | elevated (stale) |
| EQIX | dc_reit | 100.7 | 12.4% | 25.2 | 3.6 | 4.6x | 7.5x | 16.1% | 0.3x | 1.63 | 0.0% | 0.0% | 1 | .... | low |
| ALAB | hardware | 38.0 | 120.9% | 0.0 | 1.4 | -3.0x | ∞ |  | 0.0x | 13.76 | 0.0% | 0.0% | 0 | .... | low |
| AMD | hardware | 804.3 | 44.3% | 7.1 | 15.8 | -1.0x | 46.3x | 88.7% | 0.0x | 5.28 | 0.0% | 0.0% | 2 | .... | low |
| ANET | hardware | 254.1 | 44.3% | 0.0 | 14.4 | -2.5x | ∞ |  | 0.0x | 9.16 | 0.0% | 0.0% | 0 | .... | low |
| AVGO | hardware | 1642.5 | 55.0% | 61.1 | 24.0 | 0.8x | 15.2x | 70.2% | 0.0x | 4.35 | 0.0% | 0.0% | 1 | .... | low |
| CLS | hardware | 29.0 | 66.8% | 0.8 | 4.0 | -1.8x | 20.9x | 63.8% | 0.0x |  | 0.0% | 0.0% | 1 | .... | low |
| COHR | hardware | 53.2 | 49.9% | 4.0 | 1.8 | 1.3x | 14.8x | -86.7% | 0.0x | 3.59 | 0.0% | 0.1% | 0 | .... | low |
| CRDO | hardware | 21.5 | 107.5% | 0.0 | 0.9 | -1.5x | ∞ |  | 0.0x | 13.05 | 0.0% | 0.0% | 0 | .... | low |
| DELL | hardware | 245.3 | 70.8% | 34.7 | 11.6 | 1.1x | 13.2x | 23.8% | 0.4x | 1.05 | 0.0% | 0.2% | 3 | .Z.. | elevated |
| HPE | hardware | 63.7 | 30.8% | 20.2 | 6.2 | 2.0x |  | 15.5% | 0.3x | 1.00 | 0.0% | 0.2% | 0 | .Z.. | elevated |
| LITE | hardware | 55.6 | 136.5% | 2.8 | 2.0 | 0.5x | 168.1x | 5.6% | 1.4x | 1.11 | 0.0% | 0.4% | 1 | .... | low |
| MU | hardware | 861.1 | 256.3% | 5.2 | 43.4 | -0.4x | ∞ | 1123.1% | 0.0x | 10.21 | 0.0% | 0.0% | 0 | .... | low |
| NVDA | hardware | 3628.7 | 95.8% | 33.4 | 22.4 | 0.0x | 362.9x | 423.0% | 0.0x | 12.99 | 0.0% | 0.0% | 1 | .... | low |
| SMCI | hardware | 17.1 | 297.5% | 4.7 | 6.9 | -0.3x | 25.2x | -40.9% | 0.0x | 7.18 | 0.4% | 2.0% | 0 | .... | low |
| AMZN | hyperscaler | 2798.2 | 16.0% | 195.8 | 114.2 | 0.4x | 36.6x | -42.4% | 0.1x | 2.54 | 0.0% | 0.0% | 1 | .... | low |
| GOOGL | hyperscaler | 3607.9 | 23.6% | 131.2 | 265.1 | -0.7x | 51.5x | -4.9% | 0.0x | 6.52 | 0.0% | 0.0% | 0 | .... | low |
| META | hyperscaler | 1614.6 | 28.8% | 84.0 | 82.4 | 0.0x | 34.2x | 22.1% | 0.0x | 4.32 | 0.0% | 0.0% | 0 | .... | low |
| MSFT | hyperscaler | 3468.8 | 18.8% | 112.2 | 64.5 | 0.2x | 65.5x | 66.6% | 0.0x | 4.96 | 0.0% | 0.0% | 0 | .... | low |
| ORCL | hyperscaler | 325.6 | 29.6% | 139.3 | 37.1 | 2.6x | 6.9x | -15.5% | 0.2x | 1.06 | 1.4% | 0.2% | 0 | .Z.. | elevated |
| CRWV | neocloud | 30.5 | 133.6% | 48.2 | 4.2 | 7.4x | 2.5x | -49.9% | 2.6x | -1.09 | 19.7% | 22.2% | 6 | PZ.L | high |
| NBIS | neocloud | 28.4 | 479.0% | 4.8 | 3.7 | ∞ | -3.2x | -76.3% | 0.0x | 2.83 | 1.6% | 3.7% | 0 | ..CL | high (stale) |
| BE | power_cooling | 67.2 | 144.9% | 2.5 | 2.5 | 0.1x | 20.8x | 2.2% | 0.0x | 3.19 | 0.0% | 0.1% | 1 | .... | low |
| CEG | power_cooling | 93.4 | 44.5% | 24.7 | 0.7 | 2.2x | 9.9x | -7.9% | 0.1x | 1.56 | 0.0% | 0.0% | 4 | .... | low |
| OKLO | power_cooling | 4.4 |  | 0.0 | 1.6 | -1.0x | ∞ | -58944.1% | 0.0x | 35.74 | 0.0% | 0.0% | 0 | ..C. | elevated |
| TLN | power_cooling | 17.3 | 125.2% | 9.7 | 0.3 | 9.4x | 1.5x | 2.0% | 0.1x | 0.09 | 0.0% | 0.2% | 1 | .ZCL | high |
| VRT | power_cooling | 79.1 | 39.3% | 2.9 | 3.5 | -0.2x | 123.4x | 102.4% | 0.0x | 3.18 | 0.0% | 0.0% | 1 | .... | low |
| VST | power_cooling | 45.4 | 21.7% | 21.3 | 2.7 | 2.6x | 6.5x | 12.7% | 0.0x | 1.34 | 0.0% | 0.0% | 6 | .... | low |

## What the options price

Median of the 5 sessions 2026-11-26..2026-12-03; changes vs the 5 sessions to 2026-09-03. Skew = IV of the 25Δ put −
IV of the 50Δ put on the expiration nearest 30 days. Tail = risk-neutral probability the stock is below half of
today's price within a year (from the put struck nearest ½ × spot on the longest 180-450 DTE expiration, annualized).

| Symbol | Flag | iv30 | Δ iv30 3 m | IV rank | Skew 25Δ−50Δ put | Δ skew 3 m | P(S<½S) 1 y (tail) | tail DTE / K | Put/call 20 d | vs 1-y median | rv252 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| APLD | high | 100.1% | 25.4% | 48.4% | 5.8% | 10.0% | 43.7% | 415 / 0.55 | 0.39 | 1.0x | 107.9% |
| BTDR | low (stale) | 139.5% | 47.4% | 74.7% | 3.9% | 3.5% | 65.6% | 198 / 0.51 | 1.68 | 3.9x | 110.7% |
| CIFR | high | 122.2% | 27.8% | 32.4% | 1.4% | 1.1% | 45.3% | 415 / 0.53 | 0.27 | 0.7x | 114.2% |
| CORZ | high | 86.0% | 19.9% | 43.4% | 0.0% | 6.2% | 50.3% | 202 / 0.53 | 0.66 | 1.7x | 78.7% |
| GLXY | high | 109.9% | 25.8% | 56.6% | 9.8% | 10.6% | 55.0% | 227 / 0.59 | 1.55 | 3.7x | 98.5% |
| HUT | high | 101.1% | 10.9% | 35.5% | 11.7% | 11.5% | 49.9% | 228 / 0.51 | 0.56 | 1.0x | 111.0% |
| IREN | high | 114.3% | 35.6% | 52.3% | 9.8% | 11.4% | 47.3% | 416 / 0.51 | 0.62 | 1.1x | 112.5% |
| WULF | high | 96.1% | 16.5% | 35.5% | 5.2% | 6.8% | 41.0% | 381 / 0.54 | 0.39 | 1.0x | 95.0% |
| DLR | elevated (stale) | 36.6% | 9.6% | 51.9% | 4.6% | 5.2% | 12.3% | 227 / 0.58 | 2.99 | 3.4x | 29.1% |
| EQIX | low | 33.1% | 3.2% | 33.8% | 6.3% | 6.0% | 10.9% | 244 / 0.55 | 1.56 | 1.4x | 27.3% |
| ALAB | low | 97.0% | 21.9% | 34.4% | -0.5% | -0.2% | 34.1% | 415 / 0.51 | 0.65 | 1.0x | 105.5% |
| AMD | low | 65.3% | 17.8% | 43.8% | 6.7% | 6.0% | 21.1% | 416 / 0.50 | 0.82 | 1.1x | 75.9% |
| ANET | low | 56.5% | 10.3% | 32.4% | 5.1% | 4.8% | 18.2% | 415 / 0.46 | 0.79 | 1.2x | 59.6% |
| AVGO | low | 55.4% | 6.5% | 47.6% | 4.1% | 6.4% | 14.5% | 416 / 0.49 | 0.82 | 1.2x | 49.4% |
| CLS | low | 77.7% | 14.7% | 46.4% | 5.5% | 4.8% | 34.1% | 262 / 0.47 | 0.44 | 0.6x | 80.4% |
| COHR | low | 84.5% | 14.4% | 41.5% | 4.1% | 4.8% | 35.4% | 416 / 0.54 | 0.73 | 0.8x | 94.5% |
| CRDO | low | 106.8% | 25.8% | 32.2% | 1.3% | 1.7% | 36.9% | 416 / 0.51 | 0.68 | 1.0x | 101.1% |
| DELL | elevated | 69.6% | -1.7% | 37.9% | 5.3% | 2.3% | 29.0% | 416 / 0.52 | 0.82 | 0.9x | 85.1% |
| HPE | elevated | 60.7% | -10.1% | 32.6% | 4.6% | 13.6% | 21.2% | 415 / 0.47 | 0.69 | 1.3x | 66.5% |
| LITE | low | 84.6% | 12.8% | 21.1% | -1.0% | -1.4% | 28.4% | 415 / 0.51 | 0.59 | 0.7x | 101.6% |
| MU | low | 76.2% | 14.3% | 44.8% | 6.0% | 6.8% | 23.0% | 416 / 0.51 | 0.77 | 1.0x | 88.0% |
| NVDA | low | 53.8% | 21.2% | 50.6% | 2.5% | 1.6% | 14.6% | 416 / 0.50 | 0.71 | 1.2x | 52.3% |
| SMCI | low | 78.5% | 9.9% | 43.4% | 7.7% | 8.0% | 35.8% | 416 / 0.51 | 0.51 | 1.4x | 95.2% |
| AMZN | low | 34.8% | 6.1% | 36.5% | 1.6% | 0.7% | 8.4% | 416 / 0.50 | 0.55 | 1.2x | 34.7% |
| GOOGL | low | 34.6% | 7.5% | 40.0% | 1.3% | 0.9% | 9.0% | 416 / 0.50 | 0.50 | 1.0x | 34.5% |
| META | low | 39.7% | 4.9% | 41.8% | 2.6% | 2.7% | 12.1% | 416 / 0.52 | 0.51 | 0.9x | 42.7% |
| MSFT | low | 31.8% | 7.5% | 47.5% | 2.1% | 1.0% | 7.5% | 416 / 0.50 | 0.74 | 1.4x | 34.1% |
| ORCL | elevated | 78.3% | 11.8% | 74.9% | 8.2% | 8.0% | 25.3% | 416 / 0.51 | 0.83 | 1.5x | 61.5% |
| CRWV | high | 98.1% | 29.0% | 45.1% | 7.6% | 8.4% | 39.5% | 416 / 0.49 | 0.86 | 1.2x | 104.3% |
| NBIS | high (stale) | 104.4% | 26.2% | 35.0% | 6.6% | 7.5% | 43.7% | 416 / 0.48 | 0.71 | 1.1x | 117.0% |
| BE | low | 87.6% | 6.6% | 9.9% | 5.7% | 7.1% | 35.2% | 416 / 0.51 | 0.75 | 0.9x | 114.4% |
| CEG | low | 44.7% | 5.7% | 13.1% | 1.4% | 1.0% | 14.6% | 416 / 0.52 | 1.14 | 1.2x | 50.3% |
| OKLO | elevated | 85.3% | 13.7% | 31.4% | 4.5% | 6.6% | 44.2% | 199 / 0.46 | 0.58 | 1.0x | 93.7% |
| TLN | high | 51.1% | 0.3% | 13.0% | 3.6% | -3.7% | 15.6% | 307 / 0.48 | 0.63 | 1.1x | 59.0% |
| VRT | low | 63.7% | 11.2% | 35.2% | -1.6% | -2.6% | 27.1% | 415 / 0.51 | 1.17 | 1.1x | 73.2% |
| VST | low | 46.0% | 4.3% | 21.8% | 3.7% | 3.7% | 15.2% | 415 / 0.50 | 0.99 | 1.5x | 53.8% |

## CoreWeave and the hosts: debt growth

Largest tagged debt total per calendar quarter end (USD bn; names with other fiscal quarters show blanks):

| Symbol | 2024-12-31 | 2025-03-31 | 2025-06-30 | 2025-09-30 | 2025-12-31 | 2026-03-31 | 2026-06-30 | 2026-09-30 |
|---|---|---|---|---|---|---|---|---|
| APLD |  |  |  |  |  |  |  |  |
| CIFR | 0.0 |  | 0.2 | 1.5 | 3.2 | 5.2 | 6.0 | 6.0 |
| CORZ | 1.1 | 1.1 | 1.1 | 1.1 | 1.1 | 2.1 | 4.4 | 4.4 |
| GLXY | 0.8 |  | 0.7 | 1.2 | 2.9 | 3.1 | 3.3 | 6.7 |
| HUT | 0.3 | 0.3 | 0.3 | 0.3 | 0.4 | 0.4 | 7.7 | 7.7 |
| IREN |  |  | 1.0 |  |  |  | 7.7 | 10.0 |
| WULF | 0.5 | 0.5 | 0.5 |  | 3.1 | 3.1 | 1.1 | 1.6 |
| DLR |  |  |  |  |  |  |  |  |
| DELL |  |  |  |  |  |  |  |  |
| HPE |  |  |  |  |  |  |  |  |
| ORCL |  |  |  |  |  |  |  |  |
| CRWV | 8.0 | 8.8 | 11.2 | 14.2 | 21.6 | 25.1 | 35.6 | 47.5 |
| NBIS |  |  |  |  | 4.8 |  |  |  |
| OKLO |  |  |  |  | 0.0 |  | 0.0 |  |
| TLN | 3.0 | 3.0 | 3.0 | 3.0 | 6.9 | 6.9 | 9.7 | 9.7 |

CoreWeave's debt went from $8.0B (2024-12) to $47.5B (2026-09) while its equity value is $30.5B: the market value of
equity is below the debt it supports, which is what drives its 19.7% Merton PD. $11.0B comes due in the next 12 months
against $4.1B of cash (plus short-term investments: 2.6x). Six 8-K item 2.03 filings (new direct financial
obligations) in the last year. Interest on the latest quarter × 4 ($3.1B) is above the annualized YTD figure ($2.4B):
at that run rate and the YTD EBITDA rate, EBITDA / interest would be about 1.9x, under the 2x line (descriptive, not
used in the flag).

## Method

- Universe: 36 names picked by hand before any metric (PLAN.md), by business line; growth is reported, not used as a
  filter. BTDR (IFRS filer, last us-gaap balance sheet 2025-06) has no fundamentals.
- Fundamentals: `lake.silver.financial_facts`, us-gaap, USD, the latest filing per period as known on 2026-12-03.
  Debt = each tagging style's total at its latest period within 200 days of the balance-sheet date, then the largest
  (variant 1); finance leases added when the style excludes them; operating leases left out of debt.
- Merton: Bharath-Shumway naive model, risk-neutral drift, T = 1 year, default point = debt due in 12 months + half
  of the rest, r = 1-year par yield.
- H1: Spearman ρ between two mean-rank scores over names with fresh filings (≤ 200 days); permutation test with
  10,000 shuffles. Merton PD is in neither score (it uses iv30).

## Data notes

| Symbol | Balance sheet | Debt tag | Debt as of | Tags found | Smallest tag total | Flows days | Interest (latest quarter × 4) | Interest (annualized YTD) |
|---|---|---|---|---|---|---|---|---|
| APLD | 2026-08-31 | notes | 2026-08-31 | 1 | 6.4 | 91 | 0.3 | 0.3 |
| BTDR |  |  |  | 0 |  |  |  |  |
| CIFR | 2026-09-30 | instrument_carrying | 2026-09-30 | 3 | 5.6 | 272 | 0.2 | 0.2 |
| CORZ | 2026-09-30 | instrument_carrying | 2026-09-30 | 4 | 2.1 ⚠ | 272 | 0.2 | 0.1 |
| GLXY | 2026-09-30 | notes | 2026-09-30 | 1 | 7.0 | 272 | 0.4 | 0.2 |
| HUT | 2026-09-30 | instrument_carrying | 2026-09-30 | 1 | 7.7 | 272 | 0.4 | 0.2 |
| IREN | 2026-09-30 | instrument_carrying | 2026-09-30 | 4 | 3.7 ⚠ | 91 | 0.3 | 0.3 |
| WULF | 2026-09-30 | ltd | 2026-03-31 | 3 | 1.6 ⚠ | 272 | 0.2 | 0.2 |
| DLR | 2026-03-31 | reit_notes | 2026-03-31 | 1 | 18.0 | 89 | 0.5 | 0.5 |
| EQIX | 2026-09-30 | ltd | 2026-09-30 | 3 | 0.0 ⚠ | 272 | 0.7 | 0.6 |
| ALAB | 2026-09-30 |  |  | 0 |  | 272 |  |  |
| AMD | 2026-09-26 | combined | 2026-09-26 | 2 | 7.1 | 272 | 0.2 | 0.2 |
| ANET | 2026-09-30 |  |  | 0 |  | 272 |  |  |
| AVGO | 2026-08-02 | combined | 2026-08-02 | 5 | 57.2 | 272 | 3.1 | 3.2 |
| CLS | 2026-09-30 | debt_and_leases | 2026-09-30 | 1 | 0.8 | 272 | 0.1 | 0.1 |
| COHR | 2026-09-30 | ltd | 2026-09-30 | 3 | 3.3 | 91 |  | 0.1 |
| CRDO | 2026-10-31 |  |  | 0 |  | 181 |  |  |
| DELL | 2026-07-31 | instrument_carrying | 2026-07-31 | 3 | 34.5 | 181 | 1.6 | 1.6 |
| HPE | 2026-07-31 | combined | 2026-07-31 | 3 | 17.3 | 272 |  |  |
| LITE | 2026-09-26 | ltd_parts | 2026-09-26 | 3 | 0.0 ⚠ | 90 | 0.0 | 0.0 |
| MU | 2026-09-03 | debt_and_leases | 2026-09-03 | 2 | 2.8 ⚠ | 370 |  | 0.1 |
| NVDA | 2026-07-26 | ltd | 2026-07-26 | 2 | 33.4 | 181 | 0.9 | 0.7 |
| SMCI | 2026-09-30 | convertible | 2026-09-30 | 2 | 4.0 | 91 | 0.3 | 0.3 |
| AMZN | 2026-09-30 | ltd | 2026-09-30 | 3 | 173.1 | 272 | 6.8 | 5.1 |
| GOOGL | 2026-09-30 | instrument_carrying | 2026-09-30 | 2 | 126.1 | 272 | 3.9 | 3.7 |
| META | 2026-09-30 | instrument_carrying | 2026-09-30 | 3 | 83.7 | 272 | 3.5 | 2.9 |
| MSFT | 2026-09-30 | instrument_carrying | 2026-09-30 | 3 | 35.5 | 91 | 3.5 | 3.5 |
| ORCL | 2026-08-31 | instrument_carrying | 2026-05-31 | 4 | 42.7 ⚠ | 91 | 5.7 | 5.7 |
| CRWV | 2026-09-30 | instrument_carrying | 2026-09-30 | 3 | 24.9 ⚠ | 272 | 3.1 | 2.4 |
| NBIS | 2025-12-31 | instrument_carrying | 2025-12-31 | 3 | 4.1 | 364 |  | 0.1 |
| BE | 2026-09-30 | instrument_carrying | 2026-09-30 | 3 | 2.5 | 272 | 0.0 | 0.0 |
| CEG | 2026-06-30 | ltd_parts | 2026-06-30 | 5 | 0.7 ⚠ | 180 | 1.1 | 1.1 |
| OKLO | 2026-09-30 | ltd_parts | 2026-06-30 | 1 | 0.0 | 272 |  | 0.0 |
| TLN | 2026-09-30 | instrument_carrying | 2026-09-30 | 3 | 9.6 | 272 | 0.6 | 0.6 |
| VRT | 2026-09-30 | ltd | 2026-09-30 | 2 | 2.9 | 272 | 0.0 | 0.0 |
| VST | 2026-09-30 | instrument_carrying | 2026-09-30 | 3 | 21.1 | 272 | 1.0 | 1.1 |

⚠ = another tagging style gives a total more than 25% smaller: the debt figure depends on the tag rule (CRWV: its
`LongTermDebt` tag stopped at 2026-03 at $24.9B; WULF: its latest 10-Q tags only convertible debt, so its Q1 total
was used and may be low).

## Caveats

- **No predictive test.** Zero defaults in the option history (2024-02 onward), so this is a snapshot of who is
  levered and what the options price today, not evidence that a flag predicts a default or a drawdown.
- **Hand-picked universe** with one name each in neocloud and REIT after the stale filers drop out; the group means
  rest on few names.
- **XBRL tagging:** totals only (no dimensional facts), tag choice varies by company, some issuers lag (DLR's latest
  balance sheet in the lake is 2026-03-31, NBIS's 2025-12-31). Off-balance-sheet commitments (CoreWeave's lease and
  purchase commitments, take-or-pay contracts) are not in the debt figures.
- **Option data:** last-trade closes, not quotes; long-dated far-OTM puts are thin, so the tail numbers are noisy.
  The 3-month skew change is distorted where earnings fell inside either window (HPE reported in early September,
  inflating its ATM IV then).
- **Z'' flags** DELL, HPE and ORCL on working capital and retained earnings (buybacks), not distress; the
  multi-hit `high` rule exists for that reason.
- **No bond prices, CDS or ratings** in the lake (`docs/DATA_GAPS.md`): the credit market's own view is missing.

## Variants

Two runs, both logged in PLAN.md: run 1 (definitions as planned plus the debt tag rule); run 2 fixed two data bugs
(AMZN flow window, HPE missing interest), which moved ρ from 0.466 to 0.457 and dropped VST from the under-priced
list. One metric definition each; no grid.
