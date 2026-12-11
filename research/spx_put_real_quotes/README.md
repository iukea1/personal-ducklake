# SPX put income on real bid/ask quotes, 2010-2023 (Optlab)

Round 3 of the SPX put-income question ([round 1](../spx_put_income/README.md): model; [round 2](../spx_put_defense/
README.md): defensive rules on 2024-26 SPY×10). Plan, written before any run: [PLAN.md](PLAN.md) (one amendment).
Commands, assumptions, no-look-ahead: [VALIDATE.md](VALIDATE.md). Index: [docs/RESEARCH.md](../../docs/RESEARCH.md).
Update this when a run is added or the quote source changes.

**Question:** a $1M portfolio-margin account sells ~45 DTE SPX puts at 4-32Δ, always on, sized up with VIX to a 35%
buying-power cap. On real 16:00 bid/ask quotes, how likely is $10-15k a month net, and which defensive rule gives the
best dollars? **Run:** 2026-12-07, Optlab quote mode (`quotes: optionsdx`), lake snapshots in `variants.csv`.

**Answer: unlikely, for every rule, under the house-style margin (−15% scenario).** On the clean 2018-2023 HOLDOUT
(66 included months) no rule's mean reached $10k a month:
- **Pick** (pre-registered TRAIN criterion): **16Δ with no take profit** (hold to 21 DTE). TRAIN $7.7k a month
  (max DD −$161k, no margin call) → HOLDOUT $7.1k mean, $11.3k median, P(month ≥ $10k) 58%, P(≥ $15k) 38%, trailing
  12-month average ≥ $10k in 31% of windows, worst month −$382k (2020-03), max drawdown −$459k. Below both bars
  (70% / 70%) at $10k and $15k.
- Base 16Δ HOLDOUT $5.5k (P ≥ $10k 41%); every base delta $4.4-5.7k. The user's roll rule had the highest HOLDOUT mean
  ($8.9k) and the deepest drawdown (−$608k). Only the roll rule with a 2× stop kept HOLDOUT drawdown under $200k
  (−$183k; mean $6.8k).
- March 2020 at the bid/ask cost base 16Δ −$341k realized (−$201k economic) and −$287k at the 2020-03-23 trough
  versus February's close; every always-on rule lost $300-460k that month except the stop variant (−$37k).
- **Margin decides the dollars.** With the exchange-minimum grid (−8%, no house scenario) the same 16Δ rules average
  $9.7k (base) and $23.3k (no TP) a month on HOLDOUT, with drawdowns of −$925k and −$842k: the target becomes
  reachable on the median month only by risking most of the account in one crash.

> These are dollars under stated assumptions (PM proxy, 16:00 fills, $1.25 per contract per fill, SPX open as the AM
> settlement proxy). The comparison between rules is the robust part; differences under ~$1-2k a month are noise.

## Rerun

See VALIDATE.md "Reproduce" (≈ 15 min, two Optlab runs at a time). A clean-shell (`env -i`) rerun of every spec and
report step on 2026-12-07 reproduced `monthly.csv`, `trades.csv`, `spread_by_year.csv`, `zero_volume_fills.csv`,
`r1_compare.csv` and `pick.json` byte for byte, and `variants.csv` in every value except `lake_snapshot` (66758 →
66791: the weekly ingest moved the snapshot, not these quotes).

## 1. Data, windows, rule

- **Quotes:** `lake.optionsdx_spx_quotes`, 2010-01-04..2023-12-29, no 2014, no 2021-01..06 (no other month has fewer
  than 15 quoted sessions; the shortest is 2011-01 with 15). Monthly statistics leave out the 18 unquoted months;
  positions open into a gap keep their last mark, their exits wait for the next quote (the `exits deferred` column
  counts these sessions), settlement needs no quote.
- **Windows:** TRAIN 2010-01..2017-12 (84 included months: 2010 flash crash, 2011, 2015-16), HOLDOUT 2018-01..2023-12
  (66: Feb 2018, Q4 2018, March 2020, 2022). Fresh $1M each; no study had used these quotes.
- **Rule:** weekly entries at the expiry nearest 45 DTE (35-55), short put by Black-Scholes delta from the mid, sold
  at the bid; take profit 50% on the ask, else close at 21 DTE (bought at the ask). S1 VIX steps (20/25/30/35%) in
  thirds under a 35% cap; PM = FINRA 4210(g) grid (−8%..+6%) plus a −15% house point, IV held; margin call =
  liquidate largest requirement first (none happened in any run). $1.25 commission per contract per fill, no extra
  slippage; realized P&L kept out of sizing (`premium: money_market`); no T-bill interest.
- **Net** = Optlab's realized options P&L per month; cash and economic (mark-to-market) views beside it.

## 2. TRAIN 2010-2017 (selection), 41 runs

`ok` = max DD better than −$200k and no margin call. 25 of 38 candidates qualified.

| run | net mean | net med | P(≥10k) | P(≥15k) | T12≥10k | T12≥15k | worst month | max DD | peak BP | ok |
|---|---|---|---|---|---|---|---|---|---|---|
| base 4Δ | 4.3k | 4.4k | 17% | 7% | 3% | 0% | −61.6k (2011-08) | −240.0k | 67% | no |
| base 8Δ | 5.3k | 5.3k | 20% | 10% | 4% | 0% | −65.9k (2011-08) | −208.4k | 54% | no |
| base 16Δ | 5.7k | 7.1k | 27% | 12% | 7% | 0% | −73.2k (2011-08) | −183.4k | 54% | yes |
| base 25Δ | 5.4k | 8.0k | 40% | 20% | 18% | 0% | −82.6k (2010-05) | −188.0k | 54% | yes |
| base 32Δ | 6.1k | 8.8k | 40% | 23% | 27% | 0% | −88.3k (2010-05) | −195.4k | 50% | yes |
| **notp 16Δ (pick)** | **7.7k** | 7.2k | 35% | 25% | 19% | 4% | −57.7k (2010-05) | −160.7k | 51% | yes |
| notp 8 / 32Δ | 6.9k / 7.3k | 5.2k / 9.0k | 30% / 46% | 14% / 31% | 12% / 34% | | −51.1k / −91.4k | −175.6k / −164.4k | | yes |
| tp75 8 / 16 / 32Δ | 6.2k / 7.0k / 6.7k | | 23% / 32% / 49% | | | | | −208.4k / −189.7k / −199.0k | | no / yes / yes |
| tp25 8 / 16 / 32Δ | 3.2k / 4.2k / 4.1k | | | | | | | −194.9k / −174.6k / −231.7k | | yes / yes / no |
| sl200 8 / 16 / 32Δ | 1.2k / 2.8k / 4.6k | | | | | | | −119.9k / −100.7k / −121.9k | | yes |
| sl300 8 / 16 / 32Δ | 3.0k / 4.6k / 5.6k | | | | | | | −125.4k / −134.7k / −169.1k | | yes |
| uroll 8 / 16 / 32Δ | 6.0k / 5.7k / 6.9k | 5.8k / 7.2k / 9.7k | 25% / 36% / 46% | | | | −110.6k / −116.0k / −136.7k | −300.8k / −302.8k / −272.0k | | no |
| uroll+sl200 8 / 16 / 32Δ | 0.7k / 3.4k / 4.2k | | | | | | | −157.3k / −110.9k / −133.4k | | yes |
| mart 8 / 16 / 32Δ | 5.7k / 6.5k / 7.8k | 6.0k / 7.5k / 10.1k | 23% / 37% / 50% | | | | −100.7k / −103.9k / −139.2k | −335.4k / −265.1k / −261.4k | 91% / 55% / 49% | no |
| cap35 8 / 16 / 32Δ (control) | 5.7k / 6.3k / 6.9k | | | | | | | −208.4k / −183.4k / −194.3k | | (n/a) |
| anti 8 / 16 / 32Δ | 4.5k / 4.7k / 5.2k | | | | | | | −161.6k / −160.7k / −174.0k | | yes |
| w05 8 / 16 / 32Δ | −5.2k / 1.9k / 3.6k | | | | | | | −514.1k / −232.3k / −326.3k | | no |
| s2 8 / 16 / 32Δ | 3.3k / 3.6k / 3.8k | | | | | | | −129.0k / −119.6k / −119.4k | | yes |

Runner-up: no TP at 32Δ ($7.3k). Martingale's lead over `cap35` at 32Δ ($7.8k vs $6.9k) cost $67k more drawdown and
failed the constraint. Every run and column: `variants.csv`.

## 3. HOLDOUT 2018-2023 (66 months; the pick run once, the rest declared controls)

| run | net mean | net med | economic | P(≥10k) | P(≥15k) | T12≥10k | T12≥15k | worst month | max DD | peak BP | calls |
|---|---|---|---|---|---|---|---|---|---|---|---|
| **notp 16Δ (pick)** | **7.1k** | 11.3k | 7.4k | 58% | 38% | 31% | 13% | −381.8k (2020-03) | −459.2k | 42% | 0 |
| base 4Δ | 4.4k | 7.6k | 4.5k | 39% | 24% | 44% | 29% | −439.3k | −552.0k | 85% | 0 |
| base 8Δ | 4.6k | 6.9k | 4.7k | 38% | 24% | 36% | 11% | −389.2k | −454.7k | 53% | 0 |
| base 16Δ | 5.5k | 8.5k | 5.5k | 41% | 29% | 18% | 13% | −341.3k | −426.6k | 41% | 0 |
| base 25Δ | 5.7k | 9.5k | 5.9k | 45% | 29% | 16% | 11% | −350.3k | −482.3k | 38% | 0 |
| base 32Δ | 5.2k | 9.8k | 5.3k | 50% | 32% | 15% | 11% | −355.3k | −487.5k | 39% | 0 |
| uroll 16Δ | 8.9k | 9.4k | 8.9k | 48% | 39% | 44% | 16% | −461.6k | −608.3k | 52% | 0 |
| uroll+sl200 16Δ | 6.8k | 5.9k | 6.8k | 32% | 26% | 25% | 15% | −59.0k (2022-09) | −183.1k | 32% | 0 |
| mart 16Δ | 6.8k | 8.6k | 6.8k | 42% | 32% | 25% | 13% | −315.7k | −427.6k | 44% | 0 |
| cap35 16Δ | 5.9k | 8.6k | 5.9k | 42% | 30% | 20% | 13% | −338.7k | −427.0k | 45% | 0 |
| anti 16Δ | 3.5k | 8.2k | 3.5k | 36% | 23% | 15% | 11% | −369.3k | −429.0k | 43% | 0 |
| s2 16Δ | 2.1k | 5.0k | 2.1k | 26% | 17% | 11% | 4% | −299.6k | −410.7k | 38% | 0 |

Worst month 2020-03 everywhere except `uroll+sl200`. Cash-view means sit $0.2-0.8k above realized (credits of
positions still open at the end). Pick TRAIN → HOLDOUT: $7.7k → $7.1k mean, max DD −$161k → −$459k.

**Margin sensitivity (exchange minimum: grid −8%..+6%, no house point; not candidates):**

| run | net mean | net med | P(≥10k) | P(≥15k) | T12≥10k | worst month | max DD | peak BP |
|---|---|---|---|---|---|---|---|---|
| TRAIN base 16Δ | 15.1k | 19.2k | 80% | 68% | 82% | −219.8k (2011-08) | −531.1k | 65% |
| TRAIN notp 16Δ | 19.8k | 21.1k | 71% | 64% | 95% | −208.1k (2011-08) | −548.1k | 66% |
| HOLDOUT base 16Δ | 9.7k | 23.1k | 77% | 71% | 53% | −817.7k (2020-03) | −925.0k | 95% |
| HOLDOUT notp 16Δ | 23.3k | 31.1k | 70% (69.7%) | 68% | 75% | −435.4k (2020-03) | −842.4k | 70% |

No margin call even here, because the requirement is computed on the same grid that sized the book; a broker would
add house scenarios in March 2020.

## 4. What the crashes cost at bid/ask (HOLDOUT runs, 16Δ unless stated)

| run | Feb 2018: realized / economic / trough vs Jan close (day) | Mar 2020: realized / economic / trough vs Feb close (day) | peak BP Mar 2020 |
|---|---|---|---|
| base | +12.7k / +9.5k / −59.9k (02-08) | −341.3k / −200.8k / −287.4k (03-23) | 41% |
| notp (pick) | −20.2k / −2.5k / −82.2k (02-08) | −381.8k / −199.2k / −290.3k (03-23) | 42% |
| uroll | +17.3k / +11.2k / −59.9k | −461.6k / −272.0k / −469.2k (03-23) | 52% |
| uroll+sl200 | +7.9k / +9.2k / −15.0k | −36.5k / −31.9k / −128.9k (03-16) | 23% |
| mart | +22.2k / +19.1k / −59.9k | −315.7k / −174.8k / −288.4k | 39% |
| base 4Δ | +7.6k / +3.8k / −76.4k | −439.3k / −250.1k / −366.4k (03-12) | 85% |
| base 32Δ | +16.7k / +12.7k / −25.1k (02-05) | −355.3k / −211.9k / −340.2k | 39% |

Feb 2018 (VIX 37) was an intra-month dip that 45-DTE puts mostly rode out; March 2020 is where the money is lost. The
realized figure exceeds the economic one because February's open losses were realized in March.

## 5. Real quotes vs round 1's model (base 16Δ, 2013-2023, 114 included months)

A real-quote run from a fresh $1M on 2013-01-02, month by month against round 1's model HOLDOUT (`r1_compare.csv`):
- Mean net **$6.4k real vs $3.5k model** (the model priced 16Δ puts ~7% under real mids and charged 2% + 1% per
  fill; real 16:00 spreads after 2015 are ~1-3% of mid). Correlation of monthly net 0.97, economic 0.95; mean
  absolute monthly gap $5.4k.
- **March 2020:** real −$326k realized / −$184k economic vs model −$367k / −$229k; real gross premium $160k vs model
  $83k (real IVs and the VIX-step size-up). April 2020: real +$108k vs model +$61k.
- **Feb 2018:** real +$12.7k / +$9.5k vs model +$13.2k / +$8.6k; March 2018 real −$12.7k vs model −$4.8k; Q4 2018
  real −$32k (Oct) and −$36k (Dec) vs model −$23k and −$39k.
- So the model had the shape of the crashes right and the level of the income too low: on real quotes 16Δ earns
  roughly $2-3k a month more than round 1 estimated, still below $10k on the mean.

## 6. Real spreads, skips, settlements

Spread paid = Σ |fill − mid| × contracts × 100 over entries and exits, from the journal's fill rows (each names the
quote's mid). Base 16Δ:

| year | 2010 | 2011 | 2012 | 2013 | 2015 | 2016 | 2017 | 2018 | 2019 | 2020 | 2021 H2 | 2022 | 2023 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| $ per month | 4.2k | 5.4k | 3.0k | 1.6k | 2.1k | 1.1k | 0.3k | 1.0k | 0.4k | 1.9k | 0.5k | 1.1k | 0.3k |
| % of premium at mid | 8.0% | 7.3% | 9.6% | 9.0% | 5.5% | 3.3% | 2.6% | 2.7% | 1.5% | 1.5% | 1.1% | 1.3% | 0.9% |

(Per fill, i.e. half the quoted spread on each side.) TRAIN spread totals run $117-848k per run versus $36-88k on
HOLDOUT: in 2010-13 the spread alone took $1.6-5.4k of each month's income at 16Δ.
- **No-bid skips:** 0 in every run (16-32Δ at 45 DTE always had a bid; even 4Δ did).
- **Zero-volume fills:** 75 of 306 entries (25%) on TRAIN base 16Δ, 33 of 272 (12%) on HOLDOUT base, 33 of 263 on
  the pick: these sold at a quoted bid with no recorded trade that day.
- **Deferred exits:** 31-111 session-deferrals per run, nearly all positions carried into the 2014 and 2021 H1 gaps.
- **Settlements:** almost nothing is held to expiry (21-DTE exit): 0-1 AM and 0-6 PM settlements per run, no proxy.

## 7. Variant count

- 41 TRAIN configurations (38 candidates + 3 `cap35` controls); the 3 `cap35` runs failed validation once and were
  rerun (amendment 1). 12 HOLDOUT runs (the pick once + 11 declared controls). 4 sensitivity runs. 1 model-comparison
  run. 1 smoke run (2020 H1). Total 59 configurations run, 62 runs; plus the full clean-shell reproduction.

## 8. Caveats

- **Margin model:** one PM proxy (FINRA grid + −15% house, IV held), checked at the close; no house IV shock, so real
  brokers would have raised requirements and possibly forced sales in March 2020. The exchange-minimum sensitivity
  shows how far the dollars move with this one assumption.
- **Fills:** 16:00 snapshot bid/ask from one vendor; no size limits; a quoted bid may not have filled for the full size
  (25% of 2010-17 entries were on strikes with no volume that day). AM settlement uses the SPX open as a proxy.
- **Gaps:** 2014 and 2021 H1 are missing; positions open into them are carried with stale marks, and those months are
  out of the monthly statistics.
- **Selection:** 38 candidates on 84 TRAIN months; the pick's TRAIN lead over base 16Δ ($2.0k) shrank to $1.6k on
  HOLDOUT; its drawdown tripled.
- **Not modelled:** taxes (Section 1256), T-bill interest on the cash (outside "net" by design), assignment (SPX is
  cash-settled; positions close at 21 DTE).
