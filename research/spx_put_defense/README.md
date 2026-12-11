# SPX short puts on $1M: defensive and money-management rules (real option prices)

Round 2 of [research/spx_put_income/](../spx_put_income/README.md). Plan, written before any run, with four dated
amendments (the 4th = post-validation fixes): [PLAN.md](PLAN.md). Reproduction, assumptions and the no-look-ahead
table: [VALIDATE.md](VALIDATE.md). Index of studies: [docs/RESEARCH.md](../../docs/RESEARCH.md). Update this when a
phase is rerun or a variant added.

> **Read the dollars as a comparison of rules, not a forecast.** Absolute $ depend on the PM proxy (a −15% SPX fall
> at today's IV; the exchange's broad-index PM range is about −8%, which would allow far larger positions), on 2%
> slippage + 1% fee charged on last-trade closes (no quotes), on mapping SPY × 10 to SPX, and on 17-18 months per
> window with one real shock. The tails come only from a model. What the study supports is the ranking of rules
> under one fixed set of assumptions, and even there gaps under ~$2k a month are within noise.

**Question:** on real option prices only, which profit-taking, stop, entry-filter, spread, martingale or rolling rule
gives the best dollars per month for round 1's $1M SPX put rule, and does any of them make $10-15k a month likely?
**Run:** 2026-12-06; post-validation fixes rerun the same day.

**Answer: none makes $10k a month likely. On real prices the best rules beat the 16Δ base rule ($4.6k TRAIN, $5.0k
HOLDOUT) by about $1-4k a month, and those that win do it by adding size, which carries the crash tail.**
- **Pick** (pre-registered: top TRAIN mean with max DD better than −$200k and no margin call; not re-made after
  the fixes, and the rerun's ranking still puts it first): **martingale 16Δ**. TRAIN $6.7k a month (base $4.6k);
  HOLDOUT, 17 full months, $6.5k (base $5.0k), P(month ≥ $10k) 29%, P(≥ $15k) 12%, max DD −$80k. On SPX direct
  (2026-03..11) it made $4.3k against base $6.8k (−$2.5k).
- **Where martingale's gain comes from** (new `cap35` control: base sizing allowed up to martingale's 35% cap, no
  doubling). At 16Δ the looser cap adds $0.4k (TRAIN) / $0.5k (HOLDOUT) and the doubling $1.8k / $1.1k. At 8Δ TRAIN
  the cap adds $0.6k and the doubling $1.2k. At 32Δ both lose ($4.1k → $3.2k → $3.0k). On SPX the cap costs $2.7k
  and the doubling adds $0.1k. In the model's 2008 window only the doubling brought a margin call (`cap35` had none).
- **Tails (model appendix):** among base, `cap35`, martingale and anti-martingale, martingale is the worst: it lost
  $453k in 2008-11, hit −$677k max drawdown and took a margin call. Over 104 rolling 12-month starts it had a 3.8%
  margin-call rate (base 0%) and a 3.8% chance of losing more than half the account (base 1.0%). **The roll family
  goes deeper:** max drawdowns of −$530k to −$750k in 2008 and 2020, and a 6.7-7.7% chance of losing half the
  account, with no margin call.
- **Stops and entry filters** cut real-price drawdowns (the 2× stop: −$50k to −$76k vs base −$138k to −$166k) but
  earn less (TRAIN means −$2.6k to $4.2k across 8-32Δ, all below the best rules).
- **The user's roll rule** (roll unprofitable puts at 21 DTE to ~45 DTE, same strike): 16Δ TRAIN $7.6k, HOLDOUT
  $6.9k; with martingale $8.2k / $7.3k. In the model crash months, rolled positions still open at month end cost
  $148k-$283k to buy back.
- **Cash view:** it now books the buyback of positions still open at the end (fix 2), so its mean equals the
  economic view's. It differs month by month: in crash months it is $100k-$225k less negative than realized
  because each roll books a fresh credit against a bigger liability.

## Rerun

```bash
export DUCKDB_MEMORY_LIMIT=6GB; P=.venv/bin/python; S=research/spx_put_defense/defense.py
for ph in regress train holdout stress roll rollstress; do $P $S $ph; done; $P $S report
```
About 3-4 minutes, read-only. After the post-validation fixes, two clean-shell passes (`env -i`) gave
byte-identical `variants.csv`, `monthly.csv`, `trades.csv`, `stress.csv`, `stress_roll.csv` and `pick.json`.
`regress` (floor off) reproduces round 1's engine A to the cent at all seven deltas.

## 1. Data and windows

- **Earliest real data:** `option_bars` starts 2024-02-01 for every underlying; nothing older exists in the lake.
  SPY 30-60 DTE puts from 2024-02-01 (301,341 rows); SPX and XSP 30-60 DTE puts from 2026-03-02 (SPX 35-55 DTE from
  2026-03-06, so SPX's first entry week is skipped); `options_eod` quotes only from 2026-11-09. SPY × 10 (one
  SPX-equivalent unit = 10 SPY contracts) for every result; SPX direct where it exists.
- **TRAIN 2024-02-01..2025-06-30 (17 months), HOLDOUT 2025-07-01..2026-12-03** (17 full months; 2026-12 has 3
  sessions and is left out of every monthly statistic, kept in `monthly.csv` as `partial = 1` and in max DD).
- **Disclosure:** 2026-01-02..2026-12-03 was the TEST window of the short-put robustness study, and round 1 showed the
  base rule over 2024-26. HOLDOUT is fresh only for the choice among defensive variants.

## 2. Results on real prices (SPY × 10)

**Views.** Realized = closed legs' P&L (a roll realizes the old leg). Economic = mark-to-market P&L change. Cash =
credits received (incl. roll credits) − buybacks − fees, with positions open at the last full month's end debited
at their marks there. Over a window, Σ cash = Σ economic, so their means are equal; medians and single months
differ. All after 2% slippage (min $0.05) and a 1% fee per leg per fill, no T-bill interest. `ok` = max DD better
than −$200k and no margin call. T12 ≥ $10k is 0% except `uroll+notp` 32Δ (TRAIN 33%, HOLDOUT 67%) and
`uroll+mart` / `uroll+cap35` 32Δ HOLDOUT (33%).

### TRAIN (selection window); full table: `defense.py report`

| family | variant (Δ) | realized mean | realized med | economic (= cash) mean | cash med | P(≥10k) | P(≥15k) | max DD | worst month | ok |
|---|---|---|---|---|---|---|---|---|---|---|
| base | base 4-32Δ | 3.9k-6.0k | 3.7k-8.2k | 3.9k-6.0k | 4.0k-7.9k | 18-41% | 0-18% | −128k to −189k | −10.5k to −65.0k | yes |
| | base 16Δ | 4.6k | 5.1k | 4.6k | 6.3k | 24% | 12% | −138.2k | −23.2k | yes |
| sizing control | **cap35 8/16/32** | 4.5k / 4.9k / 3.2k | 4.0k / 5.1k / 8.5k | 4.5k / 4.9k / 3.2k | | 24% / 24% / 47% | 0% / 12% / 12% | −166.2k / −132.5k / −163.1k | | yes |
| profit taking | tp25 8/16/32 | 2.7k / 3.2k / 2.9k | | | | 12% / 0% / 18% | | −161.5k / −130.4k / −142.9k | | yes |
| | tp75 8/16/32 | 5.4k / 4.6k / 3.7k | | | | 35% / 29% / 35% | | −225.5k / −206.8k / −189.9k | | no / no / yes |
| | notp 8/16/32 | 5.3k / 5.2k / 4.2k | | | | 29% / 29% / 41% | | −206.8k / −206.8k / −196.9k | | no / no / yes |
| | roll21 8/16/32 | 4.9k / 5.9k / 6.5k | 3.6k / 5.1k / 10.0k | 4.9k / 5.9k / 6.5k | | 18% / 24% / 59% | 12% / 12% / 18% | −163.5k / −131.8k / −149.7k | | yes |
| stops | sl150 8/16/32 | 3.7k / 0.8k / 0.0k | | | | 18% / 12% / 18% | | −45.7k / −59.3k / −72.4k | | yes |
| | sl200 8/16/32 | 4.2k / 3.1k / 4.0k | | | | 24% / 24% / 47% | | −50.1k / −59.2k / −76.4k | | yes |
| | sl300 8/16/32 | 1.7k / 0.1k / 1.5k | | | | | | −98.2k / −103.5k / −114.8k | | yes |
| | dstop40 8/16/32 | −2.6k / 1.1k / 0.6k | | | | | | −162.9k / −90.9k / −56.8k | | yes |
| | dstop50 8/16/32 | 1.9k / 1.2k / −0.2k | | | | | | −169.4k / −92.9k / −97.3k | | yes |
| | dd05 8/16/32 | 3.0k / 2.5k / −1.7k | | | | | | −164.2k / −124.4k / −133.9k | | yes |
| | dd10 8/16/32 | 3.8k / 3.5k / 1.4k | | | | | | −164.2k / −124.4k / −157.6k | | yes |
| entry defense | contango 8/16/32 | 1.6k / 0.8k / −0.4k | | | | | | −102.8k / −74.9k / −129.8k | | yes |
| | vixjump 8/16/32 | 2.2k / 1.9k / 0.6k | | | | | | −164.2k / −124.4k / −157.6k | | yes |
| spreads | w05 8/16/32 | 1.2k / 1.8k / 2.5k | | | | | | −208.5k / −181.5k / −169.3k | | no / yes / yes |
| | w10 16/32 | 1.7k / −1.2k | 8.5k / 13.4k | | | 41% / 53% | | −184.9k / −262.9k | | yes / no |
| sizing | **mart 16 (pick)** | **6.7k** | 5.4k | 6.7k | 6.8k | 24% | 12% | −132.5k | −17.5k | yes |
| | mart 8/32 | 5.7k / 3.0k | | | | 29% / 47% | | −166.2k / −220.7k | | yes / no |
| | anti 8/16/32 | 2.9k / 3.3k / 2.9k | | | | | | −166.2k / −140.2k / −158.6k | | yes |
| combos | roll21 + dd10 or sl200/sl300 + vixjump (12) | −2.5k to 2.8k | | | | | | −35.6k to −164.2k | | yes |
| roll (user) | uroll 8/16/32 | 6.6k / 7.6k / 1.6k | 4.6k / 6.6k / 9.5k | 6.6k / 7.6k / 1.6k | | 29% / 29% / 47% | 6% / 18% / 29% | −149.0k / −122.3k / −264.8k | 1.4k / −7.3k / −89.1k | yes / yes / no |
| | uroll+best (sl200 / dd10 / notp) | 4.3k / 6.6k / 7.7k | | 4.3k / 6.6k / 8.3k | | 24% / 24% / 53% | | −50.1k / −108.5k / −251.4k | | yes / yes / no |
| | uroll+cap35 8/16/32 | 7.2k / 7.4k / 0.4k | | | | 35% / 29% / 53% | | −149.0k / −122.3k / −295.1k | | yes / yes / no |
| | uroll+mart 8/16/32 | 7.6k / 8.2k / 1.1k | 7.6k / 5.8k / 10.0k | 7.6k / 8.2k / 1.1k | | 41% / 35% / 53% | 6% / 12% / 29% | −149.0k / −122.3k / −295.1k | | yes / yes / no |

Combinations (PLAN): per delta, the best two profit-taking rules × the best two stops × the better filter, from
`pick.json` `combos_chosen`: 8Δ and 16Δ `roll21` + base × `sl200` + `dd10` × `vixjump`; 32Δ `roll21` + `notp` ×
`sl200` + `sl300` × `vixjump`. No combination beat its parts. The top three TRAIN candidates sit within $0.8k a
month (martingale 16Δ $6.7k, `roll21` 32Δ $6.5k, base 12Δ $6.0k).

**Intraday-trigger sensitivity** (Optlab's `trigger: intraday`, not selectable): the 2× stop at 8/16/32Δ made
$4.4k / $3.0k / $0.9k vs $4.2k / $3.1k / $4.0k at the close, with max DD −$24k / −$46k / −$68k vs −$50k / −$59k /
−$76k. Base at the intraday trigger: $3.4k / $3.6k / $2.8k vs $3.9k / $4.6k / $4.1k.

### HOLDOUT 2025-07..2026-11 (17 full months; run once) and SPX direct (2026-03..11, 9 months)

| run | realized mean | realized med | economic (= cash) mean | cash med | P(≥10k) | P(≥15k) | worst month | max DD | peak margin | calls |
|---|---|---|---|---|---|---|---|---|---|---|
| **mart 16Δ (pick)** | **6.5k** | 7.1k | 6.6k | 8.3k | 29% | 12% | −22.5k | −80.4k | 44% | 0 |
| base 16Δ (control) | 5.0k | 7.1k | 5.0k | 8.1k | 24% | 6% | −30.7k | −79.5k | 34% | 0 |
| cap35 16Δ (control) | 5.4k | 7.1k | 5.5k | 7.7k | 29% | 6% | −30.7k | −80.4k | 41% | 0 |
| anti 16Δ (control) | 4.5k | 7.1k | 4.6k | 8.1k | 18% | 6% | −30.7k | −79.5k | 33% | 0 |
| uroll 8 / 16 / 32Δ | 8.0k / 6.9k / 8.3k | 7.0k / 7.2k / 10.9k | 8.3k / 7.0k / 7.6k | | 24% / 29% / 59% | 6% / 6% / 29% | 2.0k / −38.7k / −57.2k | −62.3k / −60.7k / −124.2k | 34-38% | 0 |
| uroll+best 8 / 16 / 32Δ | 2.1k / 6.9k / 4.7k | | 2.0k / 7.0k / 5.3k | | 12% / 29% / 53% | | | −56.9k / −60.7k / −162.8k | | 0 |
| uroll+cap35 8 / 16 / 32Δ | 8.3k / 7.3k / 8.3k | | 8.6k / 7.4k / 7.4k | | 24% / 35% / 65% | | | −62.3k / −71.0k / −149.1k | | 0 |
| uroll+mart 8 / 16 / 32Δ | 8.3k / 7.3k / 8.6k | 7.0k / 7.2k / 14.3k | 8.6k / 7.3k / 7.7k | | 24% / 35% / 65% | 6% / 18% / 41% | | −62.3k / −72.7k / −149.1k | 38-43% | 0 |
| SPX: mart 16Δ (pick) | 4.3k | 7.1k | 4.4k | 7.7k | 44% | 22% | −46.1k | −117.1k | 41% | 0 |
| SPX: base 16Δ | 6.8k | 4.3k | 7.3k | 7.1k | 33% | 11% | −13.1k | −61.6k | 38% | 0 |
| SPX: cap35 16Δ | 4.2k | 7.1k | 5.0k | 7.7k | 44% | 11% | −45.1k | −95.2k | 38% | 0 |
| SPX: uroll 16Δ | 7.3k | 4.3k | 8.1k | 9.4k | 33% | 22% | −12.2k | −60.6k | 38% | 0 |

Pick TRAIN → HOLDOUT: $6.7k → $6.5k realized; max DD −$132k → −$80k (HOLDOUT has no 2025-04-size shock). On
HOLDOUT, `uroll+cap35` equals `uroll+mart` at 8Δ, and at 32Δ the doubling adds $0.3k: the looser cap does most of it.

### Roll chains (real prices)

From `variants.csv` `info` (counts over all chains; liability = month-end buyback value of rolled positions).
Representative rows: TRAIN `uroll` 16Δ 56/11/0/0 chains rolled 0/1/2/3 times; 32Δ chains reach 2-3 rolls (TRAIN
`uroll+notp` 1 chain at 3); max month-end rolled liability $13k (16Δ) and $95k-$105k (32Δ) on TRAIN, $3k-$83k on
HOLDOUT. `defense.py report` prints every run; the validator rebuilt all 191 rolls from raw closes.

### Exits at a model price

71 of 8,045 engine-A exits had no print that session and filled at a BS mark at the contract's last IV (59 take
profits, 8 rolls, 4 at 21 DTE; plus 5 spread wings). They are labelled `short_exit_source = model` in `trades.csv`.
Since fix 3 every model mark is at least intrinsic; none is below it now (the validator's check returns 0). The
floor also applies to the PM stress price, which shifts sizing: that, more than the 71 exits, moved TRAIN cells by
a median −$0.1k a month (half within −$0.16k..$0; extremes 32Δ `w05` −$1.8k, 32Δ `uroll+mart` +$1.5k, 25Δ base
+$1.3k).

## 3. Stress appendix (model engine B, labeled; not used for any choice)

Round 1's model (BS, IV = VIX × the SPY 2024-25 skew fit) on SPX, fresh $1M per window, 16Δ unless stated.

| rule | 2008-07..2009-06: worst month, max DD, calls | 2020: 2020-03, max DD | 2022: worst month, max DD | rolling 104 × 12 m: P(call), P(DD < −20%), P(DD < −50%), worst 12 m |
|---|---|---|---|---|
| base | −235k (2008-10), −482k, 0 | −367k, −485k | −38k, −85k | 0%, 15.4%, 1.0%, −312k |
| cap35 | −235k (2008-10), −487k, 0 | −367k, −485k | −38k, −102k | 0%, 15.4%, 1.0%, −304k |
| **mart (pick)** | **−453k (2008-11), −677k, 1** | −361k, −485k | −38k, −123k | **3.8%, 19.2%, 3.8%, −561k** |
| anti | −156k (2008-10), −445k, 0 | −384k, −484k | −38k, −85k | 0%, 10.6%, 0%, −339k |
| uroll 8 / 16 / 32Δ | −329k / −330k / −346k; −690k / −704k / −731k; 0 | −439k / −422k / −439k; −530k / −572k / −591k | −11k / −60k / −68k; −125k / −160k / −257k | 0%; 19% / 23% / 32%; 6.7% / 6.7% / 7.7%; −380k / −525k / −588k |
| uroll+best (sl200 / dd10 / notp) | −197k / −326k / −315k; −501k / −687k / −717k | −99k / −422k / −443k; −228k / −572k / −614k | | 0%; 7.7% / 23% / 39%; 2.9% / 6.7% / 7.7% |
| uroll+cap35 8 / 16 / 32Δ | −425k / −397k / −378k; −663k / −734k / −750k; 0 | −439k / −422k / −439k; −530k / −572k / −591k | −24k / −93k / −86k | 0%; 19% / 23% / 36%; 6.7% / 6.7% / 7.7% |
| uroll+mart 8 / 16 / 32Δ | −425k / −397k / −378k; −663k / −734k / −750k; 0 | same as uroll+cap35 | −24k / −93k / −86k | 0%; 19% / 23% / 42%; 6.7% / 6.7% / 7.7%; −371k / −575k / −582k |

No run was ruined (equity ≤ 0). In the model the roll family's `+mart` and `+cap35` rows are identical in the crash
windows: the martingale doubling adds nothing beyond the looser cap there.

**Rolling in the crash months (16Δ `uroll`):**

| month | realized | cash | economic | rolled liability at month end | margin / equity: peak in month | at month end |
|---|---|---|---|---|---|---|
| 2008-10 | −$330k | −$188k | −$323k | $248k | 60% | 30% |
| 2020-03 | −$422k | −$236k | −$272k | $169k | 68% | 36% |
| 2022-05 | −$60k | −$14k | +$34k | $56k | 42% | 26% |

All rows: `stress_roll.csv`.

## 4. Variant count

- 84 rule configurations on TRAIN: 7 base + 50 one-change variants + 12 combinations (69 pick candidates), 12
  intraday sensitivities and 3 `cap35` controls; 12 user-roll variants (amendment 3, 9 + 3 `uroll+cap35` controls).
- TRAIN was run 8 times in full: the first pass; after amendment 1 (breaker resume); after amendment 2
  (anti-martingale floor); an accidental pass that let `uroll` into the candidates; the pass that restored them; a
  clean-shell reproduction; and two clean passes after amendment 4. Runs a fix didn't touch gave identical numbers
  each time (checked).
- **Accidental look, disclosed:** in the 4th pass `uroll` 16Δ topped TRAIN ($7.2k > $6.8k then) and became the
  pick, so its HOLDOUT was computed before the restore. The roll family runs on HOLDOUT anyway. The pick stays
  martingale 16Δ.
- HOLDOUT: 7 runs (pick + base, `cap35`, anti on SPY; pick, base, `cap35` on SPX), deterministic across reruns;
  roll family 25 runs (12 TRAIN, 12 HOLDOUT, 1 SPX).
- Stress: 5 rules × (3 windows + 104 starts); roll stress 12 × 107.

## 5. Caveats

- **Dollar levels are assumption-driven** (box at the top). The ranking is the result; its top is noise-sized.
- **17 months to select on**, one real shock (2025-03/04); HOLDOUT is not clean for the base rule.
- **The real window has no crash**: stop, martingale and roll tails come from the model appendix, which uses a
  2024-25 skew on 2000-2025 and fills at closes with no gaps or liquidity limits.
- **Fills at daily closes** (last trades, not quotes); 71 exits used a model price with no print.
- **Spreads under the same 35% cap** buy far more contracts (gross $35k-$94k a month), so they don't shrink the
  dollar tail.
- **Definitional fixes** after seeing TRAIN numbers: breaker resume and anti-martingale floor (amendments 1-2), and
  the four validator fixes (amendment 4: cap control, cash view, intrinsic floor, partial month). None changed a
  tuned threshold or the pick.
