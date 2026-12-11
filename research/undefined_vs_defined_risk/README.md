# Is a naked short put less risky than a put credit spread? (SPX, real bid/ask 2010-2023)

Plan, written before the full runs: [PLAN.md](PLAN.md). Full tables: [results.md](results.md); every run and column:
[variants.csv](variants.csv). Index: [docs/RESEARCH.md](../../docs/RESEARCH.md). Run 2026-12-06, lake snapshot 68875.

**Question:** the claim is "undefined risk (a naked put) is actually less risky than defined risk (a put credit
spread)". Does that hold for a 45-DTE, 16Δ SPX short-put program on real 16:00 bid/ask quotes, and under which way of
sizing? **Decision it feeds:** should switching from naked puts to spreads be used as a risk-reduction step?

## Answer

**It depends entirely on how the position is sized, and the claim is half right.**

- **Same number of contracts:** the claim is false. Every spread had a smaller max drawdown and a smaller 5% tail
  month than the naked put, in both eras. But the naked put earned more per dollar of drawdown in both eras
  (options P&L ÷ |max DD| 2.67 vs 2.14-2.56 in 2010-17; 0.36 vs 0.01-0.35 in 2018-23). Spreads cut risk by cutting
  income faster.
- **Same portfolio-margin buying power** (how most people size): the claim is mostly true. The same buying power buys
  1.3× (2Δ wing) to 2.7× (10Δ wing) as many contracts. The naked put had the smallest 5% tail month in both eras and
  the smallest max drawdown in 2010-17. In 2018-23 the drawdowns were within $50k of each other (the narrowest spread
  was $6k better). It fails the plan's strict "all cells, both eras" bar by that one cell.
- **Spreads only help in a true crash past the long strike.** In each ordinary selloff (2010-05, 2011-08, 2015-08,
  2018-12) the spreads lost more than the naked put at equal buying power. In March 2020, the one move far past the
  wings, they lost less (−$188k to −$223k vs −$234k).
- **Narrow spreads are the worst choice under every sizing.** Four fills instead of two and thin wing quotes: in
  2010-17 the bid/ask took 60-72% of the 10Δ-wing spread's premium, and it lost money (−$15k at 2 contracts, −$362k at
  equal buying power) while the naked put made $200k / $509k.
- **Under Reg-T** the naked requirement is heavier, so the naked book is smaller. Wide (2Δ) spreads then halved the
  2018-23 drawdown (−$129k vs −$265k). Under Reg-T, wide spreads are a reasonable risk step.
- The max-loss budget regime (2% of equity per entry) was not informative: on SPX at $1M it fits under one naked
  contract after 2018 (44 naked trades, 0 for the 2Δ-wing spread).

**Decision:** don't switch from naked puts to spreads to "reduce risk" while sizing by portfolio-margin buying power.
It raises the loss in ordinary selloffs and lowers income. The real risk lever is size. If you want a defined loss,
use a wide wing (≈2Δ) **and** keep the contract count no higher than the naked book's. Avoid narrow (10Δ) wings.

## Rerun

```bash
.venv/bin/python research/undefined_vs_defined_risk/make_specs.py          # writes configs/spec_all.json (64 runs)
.venv/bin/python research/undefined_vs_defined_risk/harness.py \
    research/undefined_vs_defined_risk/configs/spec_all.json OUTDIR -j 2    # ~15 min; Optlab reads the lake READ_ONLY
.venv/bin/python research/undefined_vs_defined_risk/report.py OUTDIR > research/undefined_vs_defined_risk/results.md
```

Run under the CPU cap if it's on (`systemd-run --user --scope --slice=stocklake-cap.slice -q nice -n 10 ...`). The
harness calls `backtest/.venv/bin/python` directly, so it stays inside the slice. A second run of the 2010-17
fixed naked cell reproduced its stats and daily equity exactly.

## 1. Data, eras, rule

- **Quotes:** `lake.optionsdx_spx_quotes`, 2010-01-04..2023-12-29, 3,115 sessions (measured), no 2014, no
  2021-01..06, no 2008.
- **Eras:** ERA1 2010-2017, ERA2 2018-2023. No rule is picked here, so there's no holdout; ERA2 was the HOLDOUT of
  `spx_put_real_quotes`, so a verdict had to hold in both eras.
- **Rule:** `spx_put_real_quotes`' base without the VIX steps: weekly entries at the expiry nearest 45 DTE, short leg
  at 16Δ, sells at the bid, buys at the ask, take profit 50%, else close at 21 DTE; $1.25 per contract per fill; $1M;
  PM = FINRA grid + a −15% house point. Spreads: long put at 10Δ, 5Δ or 2Δ.
- **Sizing regimes:** `fixed` 2 contracts per entry; `bp_pm` 8% of buying power per entry, 35% cap, PM; `bp_regt` the
  same under Reg-T; `risk` 2% of equity at max loss (naked: the loss at −15%).

## 2. Core results (16Δ; dollars on $1M)

| sizing | era | structure | options P&L | max DD | CVaR 5% month | worst month | P&L ÷ \|DD\| | short notional ÷ capital |
|---|---|---|---|---|---|---|---|---|
| fixed | 2010-17 | naked | 200k | −75k | −11.7k | −22.8k | 2.67 | 0.53 |
| fixed | 2010-17 | 10Δ / 5Δ / 2Δ wing | −15k / 75k / 133k | −48k / −35k / −52k | −6.7k / −9.5k / −11.2k | −8.7k / −14.4k / −19.3k | −0.31 / 2.14 / 2.56 | 0.71 / 0.60 / 0.56 |
| fixed | 2018-23 | naked | 124k | −349k | −85.5k | −149k | 0.36 | 1.16 |
| fixed | 2018-23 | 10Δ / 5Δ / 2Δ wing | 1k / 57k / 90k | −79k / −172k / −259k | −24.9k / −49.2k / −69.6k | −31k / −72k / −108k | 0.01 / 0.33 / 0.35 | 1.32 / 1.22 / 1.19 |
| bp_pm | 2010-17 | naked | 509k | −166k | −36.6k | −64.9k | 3.07 | 1.32 |
| bp_pm | 2010-17 | 10Δ / 5Δ / 2Δ wing | −362k / 244k / 385k | −537k / −220k / −171k | −73.5k / −63.7k / −49.1k | −131k / −99k / −81k | −0.68 / 1.11 / 2.25 | 5.05 / 2.90 / 1.85 |
| bp_pm | 2018-23 | naked | 225k | −479k | −111k | −234k | 0.47 | 1.37 |
| bp_pm | 2018-23 | 10Δ / 5Δ / 2Δ wing | 87k / 233k / 209k | −473k / −496k / −522k | −131k / −122k / −117k | −188k / −202k / −223k | 0.18 / 0.47 / 0.40 | 6.96 / 2.85 / 1.78 |
| bp_regt | 2010-17 | naked | 274k | −91k | −20.1k | −34.2k | 3.03 | 0.73 |
| bp_regt | 2010-17 | 10Δ / 5Δ / 2Δ wing | −259k / 185k / 170k | −425k / −120k / −94k | −52.4k / −35.4k / −23.2k | −83k / −51k / −37k | −0.61 / 1.55 / 1.82 | 4.64 / 2.03 / 0.95 |
| bp_regt | 2018-23 | naked | 71k | −265k | −63.9k | −138k | 0.27 | 0.66 |
| bp_regt | 2018-23 | 10Δ / 5Δ / 2Δ wing | −81k / 16k / 31k | −287k / −205k / −129k | −90.0k / −62.4k / −37.3k | −122k / −88k / −54k | −0.28 / 0.08 / 0.24 | 4.76 / 1.60 / 0.73 |

Controls: SPX buy and hold on $1M, max drawdown −$187k (2010-17) and −$338k (2018-23); zero-trade cash, 0. No run
had a margin call. Verdicts by the plan's rule: `fixed` spreads less risky (naked better risk-adjusted);
`bp_pm` mixed; `bp_regt` mixed (naked better risk-adjusted); `risk` mixed and not informative.

## 3. Why: contracts per entry and selloff months (equal buying power, PM)

| structure | contracts / entry (2010-17, 2018-23) | 2010-05 | 2011-08 | 2015-08 | 2018-12 | 2020-03 | 2022-06 |
|---|---|---|---|---|---|---|---|
| naked | 5.7, 2.6 | −65k | −42k | −42k | −45k | −234k | −10k |
| 2Δ wing | 7.3, 3.3 | −81k | −49k | −46k | −51k | −223k | −8k |
| 5Δ wing | 10.4, 5.0 | −99k | −62k | −64k | −58k | −202k | −20k |
| 10Δ wing | 15.5, 11.1 | −131k | −68k | −53k | −76k | −188k | −25k |

The spread's requirement is its width, so the same buying power buys more of them. In a 5-10% selloff the short
strike gets tested and the long wing barely helps, so more contracts means a bigger loss. Only a move far past the
wing (March 2020) turns the cap into an advantage. The whole table is in `results.md`.

Friction (bid/ask paid + commissions ÷ premium collected), equal buying power: naked 12% / 3% (2010-17 / 2018-23);
2Δ wing 21% / 5%; 5Δ 30% / 6%; 10Δ 72% / 14%.

## 4. Sensitivities (declared in the plan)

- **30Δ short leg:** same picture. At 2 contracts the spreads have smaller drawdowns. At equal PM buying power the
  naked put has the smallest drawdown and tail in 2010-17 (−$159k vs −$219k to −$415k), while in 2018-23 the spreads'
  drawdowns are $49k-$91k smaller.
- **Hold to expiry, no take profit:** the spreads now hit full loss (10Δ wing: 7 times in 2010-17, 14 in 2018-23) and
  most drawdowns grow. At equal PM buying power the naked put's 2010-17 drawdown (−$362k) sits between the
  2Δ (−$348k) and 5Δ (−$372k) spreads, with the most income ($1.05M vs $0.05-0.93M).

## 5. Variants, caveats

- **Runs:** 2 smoke runs (2018, 2 contracts, before the plan), 64 planned runs, 1 determinism rerun = 67. One report
  fix after the first pass: monthly P&L is computed from each run's equity and trades for every margin model
  (Optlab returns `options_monthly` only for PM runs). No rule or threshold changed.
- **No 2008** and a single true crash (March 2020) in the quotes: the "spreads win in a crash" side rests on one month.
- **16:00 quotes only:** no intraday path, so an intraday breach that recovers is invisible. 2Δ wings are thin, and a
  missing quote keeps the last mark.
- **The PM proxy** (FINRA grid + −15% house point, IV held) sets how many contracts each structure gets. A broker
  with a harsher spread treatment or a softer naked one would move the `bp_pm` rows.
- **The `risk` regime** is too coarse at $1M on SPX (one naked contract needs a ~$60k budget at −15%); XSP or a larger
  account would be needed to test it.
- **ERA2 is not fresh:** it was `spx_put_real_quotes`' HOLDOUT. No pick is made here, so the consistency rule across
  both eras stands in for a holdout.
