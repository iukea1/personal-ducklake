# Plan: SPX short-put income on a $1M portfolio-margin account

Written 2026-12-05 before any strategy run. Only data-coverage queries (below) were run before this file.
Any change after the first run is logged in the "Amendments" section at the end with its reason.

## Question and decision

**Question:** can a $1,000,000 portfolio-margin account that sells ~45 DTE SPX puts, scaling size up with VIX under a
35%-of-buying-power margin cap, produce $10,000-$15,000 a month of net realized options P&L, and how likely is it?

**Decision it feeds:** run the program at the user's size (likely), run it smaller or as a paper trade (possible but
not reliable), or drop the income target (unlikely). The output is a distribution of monthly results, not a best
backtest.

## Prior work

- `research/short_put_robustness/`: SPY/SPX short puts in Optlab, 2024-02..2026-12. Found: half of the best saved
  config's return was T-bill interest; no filter was robust; 2% slippage per fill matters; the TEST window
  2026-01-02..2026-12-03 is **spent** for selecting a short-put rule. Its SPX $1.5M run of a 10Δ/7 DTE rule lost
  $3,742 of options P&L over 2026-02..12.
- This study adds: (1) the user's fixed rule (not a selected one), (2) dollar income per month and its distribution,
  (3) 26 years of history through 2000-02, 2008, 2011, 2015, 2018, 2020, 2022 via a Black-Scholes model calibrated
  on real option prices, (4) PM margin expansion and margin calls in stress.

## Data coverage (measured 2026-12-05, read-only)

| input | table | coverage |
|---|---|---|
| SPX close, VIX close | `lake.market_regime_daily` (silver `index_prices`) | 2000-01-03..2026-12-03, 6,771 sessions, no gaps; VIX 9.14-82.69 |
| 1M T-bill (`short_rate`) | `lake.rates_daily` | 1990-01-02..2026-12-03 |
| SPY dividends (for q) | `lake.dividends_clean` | 1993..2026 |
| SPY option IV/delta per contract | `lake.option_greeks_daily` (+ `option_bars_clean` volume) | 2024-02-01..2026-12-03; 299,670 puts at 30-60 DTE with IV |
| SPX option IV/delta | same | 30-60 DTE puts from 2026-01-30 (root SPX has long-dated rows from 2024-06-24, SPXW from 2025-06-20) |

Regimes: real option prices (engine A) cover one sharp drawdown (2025-03/04, VIX 52) and no 2008/2020/2022-style
bear market. The model (engine B) covers 2000-2026: VIX ≥ 30 on 79+111 sessions in 2008-09, 80 in 2020, 48 in 2022.

## The rule (user's, fixed)

- $1M account, portfolio margin, SPX short puts (cash-settled, European). Unit = one SPX contract (×100).
- **Entries:** first session of every week (a ladder; always some puts on). Expiry ~45 DTE: engine A takes the listed
  expiry nearest 45 calendar days within 35-55 (earlier on a tie); engine B uses exactly 45 calendar days.
- **Strike:** the put whose |delta| is nearest the cell's target. Cells: **4, 8, 12, 16, 20, 25, 32 delta.**
  Engine A: listed contracts with entry-day volume ≥ 10 and IV; skip the entry if the nearest misses by more than
  max(0.02, 0.25 × target). Engine B: solve the strike for the target delta, round to 5 points.
- **Exits (fixed, not tuned):** buy back at the close when the mark ≤ 50% of the entry credit (take profit), else
  at the close of the first session with ≤ 21 calendar DTE. No stop loss. (Close at 21 DTE was the prior study's best
  single change; it is the standard 45-DTE mechanic, used here as given.)
- **Volatility-step margin schedule** (target total PM requirement as a share of buying power = account equity),
  set from the entry day's VIX close:

  | VIX | S1 primary | S2 alternative (conservative) |
  |---|---|---|
  | < 15 | 20% | 10% |
  | 15-20 | 25% | 15% |
  | 20-30 | 30% | 20% |
  | ≥ 30 | 35% | 25% |

  Hard cap 35% for new entries in both. No other schedule will be run.
- **Sizing per entry:** target M* = schedule(VIX) × E. Room = M* − current requirement. Tranche budget =
  min(room, max(M*/3, one contract's requirement)); contracts = floor(budget / requirement per contract). So a
  tranche is about a third of the target (a 3-4 rung ladder) but at least one contract when room allows.
- **PM requirement (base):** per short put, the loss if SPX falls 15% at today's IV and time to expiry
  (Optlab's `pm_move` 0.15 convention, a house-style stress about twice the Cboe −8% index range), from the daily
  close. It expands in a crash because the put moves toward the money and its IV rises.
  **Sensitivity (one, declared):** the Cboe exchange minimum for broad-based index options, −8% (IV held), S1 only.
- **Margin call:** at a close where total requirement > equity, buy back positions (largest requirement first)
  at that close until requirement ≤ equity. Counted and reported. Equity ≤ 0 = ruin, the run stops.
- **Costs:** every fill pays slippage max(2% of the option price, $0.05) against you plus a 1% of premium fee
  (prior study's convention; $0.05 = half the SPX $0.10 tick, the SPY half-penny × 10).
- **Income accounting:** equity E = $1M + realized options P&L − withdrawals + open marks. At each month end the
  realized balance above $1M is withdrawn (it is the income); losses stay in and shrink the size until made back.
  T-bill interest (1M bill on the realized balance) is reported separately and never counted in options P&L.
- **Engine B pricing:** BS with r = 1M bill, q = trailing-365-day SPY dividends × 10 / SPX, and IV from a skew model
  fitted on real SPY option IVs (below). Daily marks at the close.

## Engines and what each answers

- **(A) Real option prices.** A simulator that reads each contract's real daily close from `option_greeks_daily`
  (close, IV, delta per contract; missing marks repriced with BS at the contract's last IV). SPY 2024-02-01..
  2026-12-03 scaled to SPX-equivalent units (1 unit = 10 SPY contracts, notional ≈ one SPX contract; prices and
  margin × 10), and SPX 2026-02-02..2026-12-03. Same rule code as B (one pricer swapped).
  Optlab cannot express a VIX-step sizing schedule, so Optlab is used as an independent check of the
  real-price simulator: 2 Optlab runs (SPX and SPY 16Δ, constant sizing, same exits/costs) compared trade by trade
  against the simulator in the same constant-sizing mode. **A answers:** what the rule earned on real fills in
  2024-2026 and how far the model is from it. It cannot answer the likelihood (no crash).
- **(B) Long-history model.** SPX and VIX closes 2000-2026. **B answers:** the monthly distribution and stress.
- **Skew model:** IV/VIX = c0 + c1·x + c2·x² + c3·L + c4·x·L + c5·τ, with x = ln(K/F)/(VIX/100 · √T),
  L = ln(VIX/20), τ = ln(DTE/30). Fitted once (least squares on binned medians) on SPY OTM options (puts x ≤ 0,
  calls x > 0), 10-70 DTE, volume ≥ 10, **2024-02-01..2025-12-31**. Checked out of sample on SPX puts 2026.
- **Validation:** B vs A on the overlap months (B run on 2024-01..2026-11 against A-SPY and A-SPX): gap in mean
  monthly gross premium and net P&L, and entry-premium ratio model/real by delta.

## Windows

Engine B runs each window separately from a fresh $1M (so a TRAIN blow-up can't contaminate HOLDOUT):
- **TRAIN 2000-01-03..2012-12-31** (13 y: 2000-02 bear, 2008-09, 2010 flash crash, 2011).
- **HOLDOUT 2013-01-02..2023-12-29** (11 y: 2015, 2018 Feb + Q4, 2020, 2022). No earlier study used these dates.
- **OVERLAP 2024-01-02..2026-12-03** (descriptive and validation only: 2024-25 was the prior study's TRAIN and 2026
  its spent TEST; nothing is selected on it). Engine A lives here.

## Criterion: which cell is headlined, and verdict bars

- **Headline cell:** on TRAIN, schedule S1, base margin: the cell with the highest P(net realized month ≥ $10k)
  among cells with no margin call and max drawdown better than −$200k; ties → lower delta. If none qualifies, no
  single cell is headlined and all are reported. That cell's HOLDOUT row is the answer; all 7 cells × 2 schedules are
  shown in every window for context.
- **Verdict bars** at target X ($10k and $15k), on HOLDOUT net realized options P&L:
  - **Likely:** P(month ≥ X) ≥ 70%, P(trailing-12-month average ≥ X) ≥ 80%, no margin call, max drawdown better
    than −$200k (−20% of the account).
  - **Possible, not reliable:** mean month ≥ X but any likely-bar fails.
  - **Unlikely:** mean month < X.
- Reported per cell/engine/window: mean and median gross premium per month, mean and median net realized P&L per
  month, P(net ≥ $10k), P(net ≥ $15k), P(T12M avg ≥ $10k / $15k), losing-month share, worst month, worst 12 months,
  max drawdown (mark-to-market cumulative P&L), peak requirement / equity vs the 35% cap, margin calls, T-bill
  interest per month.

## Variant budget (planned)

- B: 7 deltas × 2 schedules × 3 windows (one rule run per window) + 7 deltas × 3 windows for the −8% sensitivity.
  Counted as 21 configurations (each run once per window).
- A: 7 × 2 on SPY, 7 × 2 on SPX = 28 configurations.
- Optlab cross-check: 2 runs (+ 2 simulator runs in the matching constant mode).
- Skew fit: 1.
- Every rerun after a bug fix is added to the tally in the README.

## Deliverable

`research/spx_put_income/`: this PLAN, `calibrate.py` (skew fit → `skew_fit.json`), `sim.py` (both engines),
`optlab/` cross-check configs, `monthly.csv` (date, cell, engine, schedule, window, gross, net, margin %), README
(question, decision, rule, windows, criterion, variant count, results, caveats, Rerun); a row and section in
`docs/RESEARCH.md`.

## Amendments

1. 2026-12-05, after the first smoke run (before any results table): SPX 30-60 DTE puts exist in the lake only from
   **2026-03-02** (February has 35,012 SPX put bars, none at 30-60 DTE), so engine A on SPX runs
   2026-03-02..2026-12-03, not from 2026-02-02. The SPX volume join also missed the SPXW root (contract range bug);
   fixed before any reported run. Neither changes the rule; the smoke runs are counted in the variant tally.
