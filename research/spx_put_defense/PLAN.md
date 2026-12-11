# Plan: defensive and money-management rules for the $1M SPX short-put book (real option prices)

Written 2026-12-06 before any run of this study. Only the data-coverage queries below were run first. Changes after
the first run go in "Amendments" with the reason. Round 1 is `research/spx_put_income/` (merged, PR #80); its
numbers are not changed.

## Question and decision

**Question:** on real option prices only, which defensive / money-management rules (profit taking, stops, entry
filters, defined risk, martingale, anti-martingale) give the best dollar outcome for the round-1 rule, and does any
of them make $10k-$15k a month net realistic?
**Decision:** adopt the picked rule for paper trading (if it clears the objective's constraints on HOLDOUT), or keep
round 1's "unlikely" verdict.

## Prior work

- Round 1 (`research/spx_put_income/`): real prices 2024-02..2026-12 gave $4.6k-$9.2k mean net a month for the S1
  rule (4-32Δ); the model's 2013-23 holdout $3.1k-$5.9k, 2020-03 loss $340k-$427k. Round 1 already showed the S1
  base rule's 2024-26 real-price results, so the base rule's HOLDOUT numbers below are not new information.
- `research/short_put_robustness/`: SPY B0 rule; close at 21 DTE was the best single change; 2% slippage matters;
  intraday TP/SL triggers flatter results; its TEST window 2026-01-02..2026-12-03 is spent for selecting a short-put
  rule.

## Data (measured 2026-12-06)

| input | coverage |
|---|---|
| `option_bars` (all underlyings) | earliest bar 2024-02-01: there is no option history before it anywhere in the lake |
| SPY puts 30-60 DTE (`option_greeks_daily`) | 2024-02-01..2026-12-03, 301,341 rows |
| SPX puts 30-60 DTE | 2026-03-02..2026-12-03, 229,308 rows (SPX root rows from 2024-06-24 are long-dated only) |
| XSP puts 30-60 DTE | 2026-03-02..2026-12-03, 60,824 rows (same start as SPX: adds nothing earlier) |
| `options_eod` quotes | 2026-11-09..2026-12-04 only (5,120 rows) |
| SPX, VIX, VIX3M closes | `market_regime_daily` 2000-01-03..2026-12-03 (VIX3M from 2006-07-17) |

**Earliest usable real data: SPY from 2024-02-01** (mapped to SPX: 1 unit = 10 SPY contracts, as in round 1). SPX
direct from 2026-03-02, reported separately.

## Windows

- **TRAIN 2024-02-01..2025-06-30** (17 months: contains the 2025-03/04 drawdown, VIX 52).
- **HOLDOUT 2025-07-01..2026-12-03** (17 months), run once for the pick and three declared controls.
- Disclosure: 2026-01-02..2026-12-03 was the TEST window of the short-put robustness study and round 1 showed the
  S1 base rule's results over all of 2024-26. With 34 months of real option data there is no unspent window. The
  split gives TRAIN the only real stress episode (needed to judge stops) and keeps 17 months after it. The
  defensive variants themselves have never been run on 2025-07..2026-12, so HOLDOUT is a fresh test of the *choice
  among variants*, not of the base rule.
- Each window starts from a fresh $1M.

## Fixed parts of the rule (round 1, unchanged)

Weekly entries (first session of each week), listed expiry nearest 45 DTE within 35-55, strike by |delta| (entry
volume ≥ 10, miss ≤ max(0.02, 0.25 × target)), S1 VIX-step target PM requirement (VIX < 15: 20%, 15-20: 25%, 20-30:
30%, ≥ 30: 35%) under a 35% cap, tranche = min(room, max(target/3, one contract)), PM requirement = loss on a 15% SPX
fall at the leg IVs, margin call when requirement > equity (buy back largest requirement first), slippage max(2% of
price, $0.05 SPX-equivalent) + 1% fee per leg per fill, realized balance above $1M withdrawn at month end, T-bill
interest reported apart.

**Base** = that rule with take profit at 50% of the credit and close at 21 DTE (round 1 exactly).

## Deltas

Base at all 7 cells (4, 8, 12, 16, 20, 25, 32) on TRAIN for context. The rule menu runs at **8, 16 and 32Δ**: low,
middle and high of the range. Round 1 gave no reason to prefer one (real-price means $4.6k-$6.5k across cells, model
TRAIN favoured low deltas and model HOLDOUT high ones); 4Δ is left out because its PM requirement let it reach 97%
of equity in 2020 and take the only round-1 margin call.

## Rule menu (each one change from base, at 8, 16, 32Δ, TRAIN)

| family | id | rule |
|---|---|---|
| profit taking | `tp25`, `tp75` | buy back when the put's close ≤ (1 − x) × entry credit (x = 25%, 75% captured) |
| | `notp` | no take profit (hold to 21 DTE) |
| | `roll21` | at 21 DTE close and, at the same close, open the same quantity at the 45-DTE target delta (room permitting, ≤ 35% cap; entry filters apply) |
| stop loss | `sl150`, `sl200`, `sl300` | buy back when the put's close ≥ k × entry credit (k = 1.5, 2, 3; a loss of 0.5×, 1×, 2× the credit; `sl300` = Optlab `stop_loss_pct` 200) |
| | `dstop40`, `dstop50` | buy back when the short put's |delta| at the close ≥ 0.40 / 0.50 |
| | `dd05`, `dd10` | circuit breaker: no new entries (or rolls) while the account's cumulative mark-to-market P&L is more than 5% / 10% of $1M below its peak; resume when back within half that |
| entry defense | `contango` | no entry when VIX ≥ VIX3M at the entry close |
| | `vixjump` | no entry if VIX rose more than 20% in one session on the entry day or any of the 4 sessions before |
| defined risk | `w05`, `w10` | buy a 5Δ / 10Δ put on the same expiry (strike below the short); TP/SL/delta tests on the spread's net value; margin = stressed spread loss (8Δ: `w05` only) |
| sizing | `mart` | martingale: tranche budget × 2^n after n consecutive losing trades (closed P&L < 0, any position), capped by the 35% cap (not the S1 target); reset after a winning trade |
| | `anti` | anti-martingale: tranche budget × 0.5^n after n consecutive losses (floor 1/8), reset after a win |

**Execution:** every test uses the daily close and fills at that close plus slippage (no intraday knowledge). Order
at a close: stop tests (price stop, delta stop), then take profit, then 21 DTE. **Sensitivity (not selectable):**
`sl150`, `sl200`, `sl300` and base with Optlab's `trigger: intraday` semantics: the stop fires when the day's high
reaches the level and fills at max(level, open); the take profit when the day's low reaches it, at min(level,
open); stop first. A day without a bar falls back to the close test.

## Combinations (TRAIN)

Per delta: the best 2 profit-taking rules (from base `tp50`, `tp25`, `tp75`, `notp`, `roll21`) × the best 2 stop
rules (from the seven stops) × the better entry defense = up to 4 combinations. "Best" = the objective's ranking
below. Spreads and martingale are not combined.

## Objective and selection (pre-registered)

- **Objective:** mean net realized options P&L per month (after buybacks, fees, slippage; no T-bill interest).
- **Constraints:** max drawdown (cumulative mark-to-market P&L) better than −$200k (−20% of the account) and zero
  margin calls.
- **Ranking:** constraint-satisfying runs first, then mean net, higher first; ties → fewer rule changes, then lower
  delta. The intraday-trigger runs are sensitivities, not candidates.
- **Pick:** the top TRAIN run of all candidates (base at 7 deltas, the menu, the combinations). Run once on HOLDOUT
  with three declared controls that play no part in the choice: base at the pick's delta, `mart` and `anti` at the
  pick's delta. Also on SPX direct (2026-03-02..2026-12-03, inside HOLDOUT) for the pick and base.
- Reported for every run: mean / median net, mean gross, P(month ≥ $10k / ≥ $15k), P(T12 ≥ $10k / $15k) where 12+
  months exist, losing-month share, worst month, max DD, peak margin / equity, margin calls, ruin.

## Stress appendix (model engine B, labeled, not used for selection)

Round 1's model (BS, IV = VIX × skew fit) runs the pick, base, `mart` and `anti` on 2008-07-01..2009-06-30,
2020-01-02..2020-12-31 and 2022-01-03..2022-12-30 (fresh $1M each), reporting the crash months (2008-10, 2020-03,
2022 worst), window max DD, margin calls, ruin. Plus 104 rolling 12-month runs (a fresh $1M each quarter start,
2000Q1..2025Q4) per rule: P(margin call), P(max DD worse than −20%, −50%), P(ruin = equity ≤ 0). `contango` has no
VIX3M before 2006-07-17: there it doesn't block.

## Variant budget (planned)

TRAIN: base 7 + singles (8Δ: 15 + `w05`; 16Δ and 32Δ: 15 + 2 spreads each) = 7 + 50 = 57; intraday sensitivities
4 × 3 = 12; combinations ≤ 12. HOLDOUT: 4 SPY×10 + 2 SPX. Stress: 4 rules × (3 windows + 104 rolling). Plus a
regression run: the new engine's base on 2024-02-01..2026-12-03 must reproduce round 1's engine A SPY S1 numbers.
Every rerun after a fix is added in the README.

## Deliverable

`research/spx_put_defense/`: PLAN (this), `defense.py`, `variants.csv`, `monthly.csv`, `trades.csv`,
`stress.csv`, README, VALIDATE.md (commands, assumptions, no-look-ahead); a row and section in `docs/RESEARCH.md`.

## Amendments

1. 2026-12-06, after the first TRAIN pass (81 runs): the circuit breaker as written could never resume. Once it
   paused and the open puts were closed, the account had no positions, so its P&L could not climb back within half
   the limit (32Δ `dd05` traded 24 times in 17 months). Fixed to the intended "until it recovers": resume when the
   P&L is back within half the limit **or** the underlying's close regains its close on the day the breaker tripped.
   TRAIN rerun in full (all 81 runs, counted). Nothing else changed.
2. 2026-12-06, after the TRAIN pass, HOLDOUT and a first stress pass: anti-martingale could stop trading for good.
   After a few losses its budget (× 0.5^n) fell below one contract's requirement, so it opened nothing, closed
   nothing, and the losing streak never reset (model 2020: 10 trades in 12 months). Fixed to the intended "shrink
   after losses": at least one unit when the S1 target has room. Anti was not the pick and played no part in it;
   TRAIN, HOLDOUT (the pick reruns identically: deterministic) and the stress appendix were rerun, counted.
3. 2026-12-06, **user addition (registered before any run of it): roll unprofitable puts at 21 DTE** (`uroll`).
   - Trigger: at the first close with DTE ≤ 21 that the position is still open (no stop or take profit fired),
     it is *not profitable* when its buyback cost (close + slippage) ≥ the credit received for its latest leg
     (entry fill). Profitable positions follow the variant's normal rule (close at 21 DTE).
   - Action, same close: buy the put back and sell the expiry nearest 45 DTE within 30-60 at the same strike. If
     that strike has no close that session in that expiry, the nearest strike below it with a close ("strike
     changed"). Same units, unless the 35% cap (35% × equity − the other positions' requirement) is short: then
     roll as many as fit and leave the rest closed (logged "partial"). Entry filters and the circuit breaker do not
     block a roll (it is position management, not a new entry). Naked puts only.
   - Limit: at most 3 rolls per chain; after the 3rd, the next 21-DTE trigger closes the chain.
   - Take profit / stops on a rolled leg are measured against that leg's own credit.
   - Accounting: a chain id across rolls; per roll: buyback $, new credit $, net roll credit (new credit − buyback −
     fees of both fills), the chain's cumulative credit. Monthly views: **cash** = credits received (incl. roll
     credits) − buybacks paid − fees; **realized** = closed legs' P&L (a roll realizes the old leg); **economic** =
     realized + change in open marks (mark-to-market). Chain counts by rolls (0-3), chains finally closed at a loss,
     the largest month-end liability of rolled chains (buyback value).
   - Variants (12): `uroll` at 8/16/32Δ; `uroll` + the best TRAIN stop or profit-take at that delta (the top-ranked
     single from `tp25`, `tp75`, `notp`, `sl150`, `sl200`, `sl300`, `dstop40`, `dstop50`, `dd05`, `dd10`; `roll21`
     excluded as it conflicts); `uroll` + `mart`; each on TRAIN and HOLDOUT (SPY×10), plus SPX direct for `uroll`
     at 16Δ. They are a separate, user-requested family: **not** entered into the pick, which was made before this
     amendment. Stress appendix: all nine on the three crash windows and the 104 rolling starts, with month-end
     liability and margin in 2008-10, 2020-03 and 2022's worst month.
   - The chain loader's strike range widens from ≤ 1.15 × spot to ≤ 1.5 × spot so a rolled strike that is deep in
     the money after a fall still has its closes; `regress` and an unchanged-rows check confirm the other runs.
4. 2026-12-06, **post-validation fixes** (independent validator, `VALIDATION.md` in the session scratchpad; the user
   said "fix"). Written before rerunning. The pick is **not** re-made: martingale 16Δ stays the pre-registered pick.
   - (a) **35%-cap base control (`cap35`).** Martingale's tranche is capped by 35% of equity, base's by the S1
     target, so part of martingale's lead is the looser cap. New sizing `cap35` = base tranche (max(target/3, one
     unit)) capped by 35% × equity − current requirement, with no doubling. Controls, not candidates: TRAIN at 8, 16,
     32Δ; HOLDOUT and SPX at 16Δ; stress appendix at 16Δ; and `uroll+cap35` beside every `uroll+mart` (8/16/32Δ,
     TRAIN, HOLDOUT, stress). Report martingale's gain over base split into cap (cap35 − base) and doubling (mart −
     cap35).
   - (b) **Cash view at the window end:** positions still open at a run's last session have their buyback value
     (mark, no slippage, as in the economic view) debited from that month's cash, so Σ cash = Σ economic over a run.
   - (c) **Model marks floored at intrinsic:** any BS mark (engine A without a print that session, engine B always,
     and the PM stress price) is at least max(K − S, 0); a spread with a model-marked leg is at least its intrinsic
     spread. Exits filled at a model price are labelled in `trades.csv` (`short_exit_source` / `wing_exit_source`
     = `close` | `model`) and counted. `regress` runs with the floor off (to compare with round 1, which has none)
     and reports the floor's effect.
   - (d) **Partial months:** a month with fewer than 15 sessions in the run (only 2026-12, 3 sessions, at the end of
     HOLDOUT and SPX) is excluded from every monthly statistic (means, medians, P(≥ $X), T12, losing share, worst
     month); it stays in `monthly.csv` with `partial = 1` and in max drawdown (daily).
   - (e) README text errors corrected, and the absolute-dollar caveat moved to the top.
