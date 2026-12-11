# How likely is $10-15k a month? SPX put income on $1M PM (synthesis of rounds 1-3)

Round 4 of the SPX put-income question. No new backtests: this re-reads the monthly results of
[round 1](../spx_put_income/README.md) (model 2000-26 + real SPY×10 2024-26), [round 2](../spx_put_defense/README.md)
and [round 3](../spx_put_real_quotes/README.md) (real SPX bid/ask 2010-23) and turns them into probabilities with
intervals over the horizons an account owner lives through. Plan, written before any number: [PLAN.md](PLAN.md).
Index: [docs/RESEARCH.md](../../docs/RESEARCH.md). Update this when an earlier round's `monthly.csv` changes.

**Question (the user's spec):** $1,000,000 portfolio margin, SPX puts ~45 DTE at 4-32Δ, always on, sized by VIX
(20% of buying power below VIX 15, 25% at 15-20, 30% at 20-30, 35% above 30). How likely is $10-15k a month net?

## Answer: unlikely. About 1 month in 3 pays $10k; a 5-year stretch averaging $10k happens 3-9% of the time

On 184 months of real option prices (SPX bid/ask 2010-2023 + SPY×10 2024-2026), the user's rule:
- **Average month $4.7-5.5k** across 4-32Δ (90% interval roughly $1k-$8k). The median month is higher ($6-9k)
  because a few crash months (March 2020: −$340k to −$440k) eat many good ones.
- **One month:** P(≥ $10k) 26% at 4-8Δ, 32% at 16Δ, 41-46% at 25-32Δ. P(≥ $15k) 12-24%. P(losing month) 10-20%.
- **A year:** P(12-month average ≥ $10k) 14-21%. P(the year loses money) 9-16%.
- **Five years:** P(5-year average ≥ $10k) **3-6%**; ≥ $15k ~0%. The middle 5-year outcome is ~$5.4-5.7k a month at
  every delta. P(a ≥ $250k drawdown inside 5 years) 26-31% (month-end marks; daily troughs were deeper, −$427-552k).
- **Best defensive variants** (real 2010-23, 16Δ): no take profit and the user's 21-DTE roll each reach ~$7.1-7.4k a
  month, P(5-year average ≥ $10k) 20%, the roll with a 42% chance of a $250k drawdown in 5 years. Roll + 2× stop
  removes the big drawdowns (0%) but averages $4.9k.
- **Fails the bar** (P(5-year avg ≥ $10k) ≥ 70%) at every delta and every rule, by a wide margin. The long model
  history (2000-2026, with 2000-02 and 2008) agrees: 3-12%.

**What it would take:** dollars scale with the account at a fixed margin share, so a **$10k average needs about
$1.8-1.9M** (16-32Δ; $2.0-2.1M at 4-8Δ) and $15k about $2.7M, with drawdowns scaling the same way. A $10k *median* month
needs $1.1-1.4M at 16-32Δ. Round 3 showed the other route, thinner margin (exchange minimum, no house stress): $10-23k
a month on HOLDOUT but −$840-925k drawdowns on $1M, i.e. most of the account in one March 2020.

> Probabilities come from a stationary block bootstrap (6-month mean blocks, 10,000 resamples) of the real monthly
> results, so they assume the next years mix calm and crash months like 2010-2026 did (one March 2020, no 2008 on
> real prices). The dollar caveats of rounds 1-3 (PM proxy, 16:00 fills, gaps 2014 and 2021 H1) carry over.

## Rerun

```bash
.venv/bin/python research/spx_put_likelihood/likelihood.py   # ~25 s, reads only the rounds' CSVs -> summary.csv
```
Reproduced byte for byte on a second run (fixed seed 20261206). `summary.csv` has every column for every series.

## 1. Month by month (probabilities from the data; 90% intervals from the bootstrap)

| series | months | mean (90% CI) | median | P(month ≥ 10k) (90% CI) | P(≥ 15k) | P(< 0) | P(≤ −100k) | worst |
|---|---|---|---|---|---|---|---|---|
| real 4Δ base (2010-26) | 184 | 4.7k (0.7k to 7.6k) | 6.0k | 26% (18%-34%) | 12% | 10% | 1% | -439.3k (2020-03) |
| real 4Δ base (2010-23 only) | 150 | 4.3k (-0.6k to 7.8k) | 5.7k | 27% (16%-35%) | 15% | 11% | 1% | -439.3k (2020-03) |
| model 4Δ base (2000-26) | 323 | 6.0k (3.1k to 8.7k) | 5.0k | 31% (22%-39%) | 19% | 10% | 1% | -426.5k (2020-03) |
| real 8Δ base (2010-26) | 184 | 5.1k (1.6k to 7.7k) | 6.1k | 26% (18%-33%) | 14% | 11% | 1% | -389.2k (2020-03) |
| real 8Δ base (2010-23 only) | 150 | 5.0k (0.7k to 8.0k) | 6.0k | 28% (18%-35%) | 16% | 11% | 1% | -389.2k (2020-03) |
| model 8Δ base (2000-26) | 323 | 5.9k (3.4k to 8.2k) | 5.6k | 30% (22%-37%) | 20% | 12% | 1% | -390.4k (2020-03) |
| real 16Δ base (2010-26) | 184 | 5.5k (2.6k to 7.9k) | 7.1k | 32% (23%-39%) | 17% | 15% | 1% | -341.3k (2020-03) |
| real 16Δ base (2010-23 only) | 150 | 5.6k (2.0k to 8.6k) | 7.7k | 33% (24%-42%) | 19% | 15% | 1% | -341.3k (2020-03) |
| model 16Δ base (2000-26) | 323 | 4.8k (2.3k to 6.9k) | 6.8k | 34% (26%-41%) | 21% | 17% | 2% | -367.0k (2020-03) |
| real 25Δ base (2010-26) | 184 | 5.4k (2.3k to 8.2k) | 8.3k | 41% (35%-48%) | 22% | 19% | 1% | -350.3k (2020-03) |
| real 25Δ base (2010-23 only) | 150 | 5.5k (1.8k to 8.8k) | 8.7k | 43% (35%-50%) | 24% | 18% | 1% | -350.3k (2020-03) |
| model 25Δ base (2000-26) | 323 | 3.7k (0.5k to 6.4k) | 8.5k | 39% (32%-45%) | 23% | 20% | 1% | -394.4k (2008-10) |
| real 32Δ base (2010-26) | 184 | 5.5k (2.4k to 8.5k) | 9.3k | 46% (39%-52%) | 24% | 20% | 1% | -355.3k (2020-03) |
| real 32Δ base (2010-23 only) | 150 | 5.7k (2.0k to 9.2k) | 9.2k | 45% (37%-51%) | 27% | 20% | 1% | -355.3k (2020-03) |
| model 32Δ base (2000-26) | 323 | 3.2k (-0.4k to 6.2k) | 8.4k | 44% (38%-50%) | 27% | 21% | 2% | -424.2k (2008-10) |
| real 16Δ no take profit (2010-23) | 150 | 7.4k (3.6k to 11.1k) | 9.0k | 45% (36%-53%) | 31% | 19% | 1% | -381.8k (2020-03) |
| real 16Δ user roll (2010-23) | 150 | 7.1k (3.0k to 11.1k) | 8.5k | 41% (33%-49%) | 29% | 14% | 1% | -461.6k (2020-03) |
| real 16Δ roll + 2× stop (2010-23) | 150 | 4.9k (2.9k to 7.7k) | 5.5k | 28% (21%-36%) | 19% | 25% | 0% | -59.1k (2010-05) |
| real 16Δ martingale (2010-23) | 150 | 6.6k (3.1k to 9.7k) | 8.2k | 39% (30%-47%) | 25% | 14% | 2% | -315.7k (2020-03) |


## 2. Over 1, 3 and 5 years (bootstrap paths), drawdowns, account size

| series | 1y avg ≥ 10k | 3y ≥ 10k | 5y ≥ 10k | 5y ≥ 15k | 1y avg < 0 | 5y avg p5 / p50 / p95 | 5y DD ≥ 250k | 5y DD ≥ 500k | acct for 10k mean / median |
|---|---|---|---|---|---|---|---|---|---|
| real 4Δ base (2010-26) | 16% | 7% | 3% | 0% | 9% | -2.6k / 5.4k / 9.3k | 31% | 4% | 2.1M / 1.7M |
| real 4Δ base (2010-23 only) | 19% | 8% | 4% | 0% | 11% | -3.7k / 5.0k / 9.5k | 37% | 5% | 2.3M / 1.8M |
| model 4Δ base (2000-26) | 23% | 17% | 12% | 1% | 9% | -0.9k / 6.3k / 11.8k | 33% | 2% | 1.7M / 2.0M |
| real 8Δ base (2010-26) | 15% | 7% | 3% | 0% | 9% | -1.2k / 5.6k / 9.3k | 26% | 2% | 2.0M / 1.6M |
| real 8Δ base (2010-23 only) | 18% | 8% | 4% | 0% | 11% | -2.0k / 5.4k / 9.7k | 32% | 3% | 2.0M / 1.7M |
| model 8Δ base (2000-26) | 19% | 13% | 9% | 0% | 8% | -0.4k / 6.0k / 11.0k | 15% | 1% | 1.7M / 1.8M |
| real 16Δ base (2010-26) | 14% | 8% | 4% | 0% | 11% | 0.1k / 5.7k / 9.7k | 26% | 1% | 1.8M / 1.4M |
| real 16Δ base (2010-23 only) | 18% | 10% | 6% | 0% | 12% | -0.2k / 5.7k / 10.2k | 32% | 1% | 1.8M / 1.3M |
| model 16Δ base (2000-26) | 17% | 8% | 4% | 0% | 16% | -1.3k / 5.2k / 9.5k | 30% | 1% | 2.1M / 1.5M |
| real 25Δ base (2010-26) | 18% | 9% | 5% | 0% | 15% | -0.2k / 5.7k / 10.0k | 29% | 1% | 1.9M / 1.2M |
| real 25Δ base (2010-23 only) | 21% | 11% | 7% | 0% | 18% | -0.7k / 5.8k / 10.6k | 34% | 2% | 1.8M / 1.2M |
| model 25Δ base (2000-26) | 17% | 6% | 3% | 0% | 19% | -4.3k / 4.4k / 9.2k | 35% | 7% | 2.7M / 1.2M |
| real 32Δ base (2010-26) | 21% | 11% | 6% | 0% | 16% | -0.2k / 5.7k / 10.3k | 28% | 1% | 1.8M / 1.1M |
| real 32Δ base (2010-23 only) | 24% | 14% | 9% | 1% | 18% | -0.6k / 5.9k / 11.1k | 33% | 2% | 1.7M / 1.1M |
| model 32Δ base (2000-26) | 17% | 7% | 3% | 0% | 22% | -5.4k / 4.2k / 9.3k | 40% | 13% | 3.1M / 1.2M |
| real 16Δ no take profit (2010-23) | 31% | 24% | 20% | 2% | 10% | 0.8k / 7.5k / 13.4k | 32% | 1% | 1.3M / 1.1M |
| real 16Δ user roll (2010-23) | 33% | 24% | 20% | 2% | 15% | 0.1k / 7.4k / 13.3k | 42% | 4% | 1.4M / 1.2M |
| real 16Δ roll + 2× stop (2010-23) | 14% | 7% | 3% | 0% | 12% | 1.8k / 4.8k / 9.3k | 0% | 0% | 2.0M / 1.8M |
| real 16Δ martingale (2010-23) | 26% | 16% | 12% | 1% | 14% | 1.1k / 6.8k / 11.5k | 32% | 1% | 1.5M / 1.2M |

- *acct for 10k mean / median* = $1M × $10k / (mean or median month): the account at which the same rule's mean or
  median month is $10k.
- *DD* = worst fall of cumulative month-end economic P&L inside a 5-year path. It understates daily troughs (round
  3's daily HOLDOUT max drawdowns were −$427k to −$552k for the base rule).

## 3. Variant count

19 series (5 deltas × 3 sources + 4 round-3 rules), one fixed configuration each, no selection. The bar and every
metric were fixed in PLAN.md before the first run; no amendments.

## 4. Just 2024-2026, and the 50% profit buyback (added 2026-12-06)

Actual months only (no bootstrap), real SPY ×10, 2024-02..2026-11 (34 months), round 2's engine
(`tp_recent.py` → `tp_recent.csv`, ~25 s, read-only lake). The user's rule buys back at 50% of the credit, else closes
at 21 DTE; this reruns it with the buyback at 25%, 75% or none (hold to the 21-DTE close).

| strike | 50% (your rule): mean / best 12-mo avg | 25% | 75% | no buyback: mean / best 12-mo avg / 12-mo windows ≥ $10k | worst month (50% / none) |
|---|---|---|---|---|---|
| 4Δ | $6.5k / $8.9k | $4.8k | $7.2k | $7.5k / $12.2k / 35% | −$10.5k / −$36.5k |
| 8Δ | $5.4k / $7.9k | $4.0k | $6.7k | $6.8k / $11.0k / 4% | −$17.7k / −$38.1k |
| 16Δ | $4.8k / $6.5k | $3.8k | $5.5k | $5.9k / $10.0k / 0% | −$30.7k / −$30.7k |
| 25Δ | $5.1k / $9.2k | $4.0k | $6.8k | $6.6k / $13.2k / 9% | −$47.7k / −$50.3k |
| 32Δ | $4.6k / $9.7k | $3.8k | $5.6k | $5.8k / $14.2k / 9% | −$65.0k / −$55.5k |

- With the 50% buyback no 12-month window averaged $10k at any strike; holding to 21 DTE earned $1.1-1.5k a month more
  and reached $10k in some windows. A 25% buyback earned least everywhere.
- The price of holding is the crash: on real SPX bid/ask 2010-2023 at 16Δ, holding earned $7.4k vs $5.6k a month but
  lost −$382k vs −$341k in March 2020 (round 3).
- Round 2's engine gives the 50% rule within $0.5k a month of round 1's engine on the same prices (§1's R1A rows; 4Δ
  identical).
