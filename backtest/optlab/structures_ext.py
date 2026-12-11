"""Option structures beyond engine.STRUCTURES' core table: Collar (a covered-call overlay plus a protective put) and
Calendar spread (short near expiry, long far expiry, same strike). Registered into the engine's tables at import
(register()); the engine calls the few hooks below. Runbook: docs/DEBUGGING.md §4j.

Collar (portfolio mode, in engine.COVERED, so every covered-call rule applies: one unit per free round lot, called
away above the call strike at expiry, cost-basis guard, re-entry after rebuy):
  - legs: short call at call_delta + long put on the same expiry, at put_delta (collar_put_mode 'delta') or the OTM
    put whose close is nearest the call's (collar_put_mode 'zero_cost'; strike below the close and the call strike).
  - margin: covered units add nothing; the long put is paid in full (the debit leaves cash at entry).
  - expiry, raw close below the put strike: collar_put_exercise 'cash' settles the put at intrinsic and keeps the
    shares; 'sell_shares' delivers 100 shares per covered unit at the put strike (then `called_away` decides the
    buy-back, as for a call-away).
  - take_profit_pct / stop_loss_pct measure the net P&L against the call's entry premium (a zero-cost collar has no
    net premium to take a share of).
  - early_assignment 'rule' skips it (multi-leg).

Calendar spread (options-only or overlay on `ticker`):
  - legs: short near (the expiry select() picks for target_dte) + long far at the same strike, puts or calls
    (calendar_kind), the strike at put_delta/call_delta (calendar_strike 'delta') or nearest the close ('atm').
  - far expiry: from a second entry chain whose window is [far_dte - FAR_BELOW, far_dte + FAR_ABOVE] days, the one
    nearest far_dte that lists the same strike and expires at least MIN_GAP days after the near one.
  - Leg.xdays = days from the near to the far expiry: T for IV, model marks and PM stress uses it per leg.
  - Reg-T margin = net debit (engine.margin_unit's debit-spread branch: same strike, long covers short).
  - exit: at the near expiry close both legs close (near at intrinsic, far at its mark: bar close, or the
    mark_missing model), with fees/slippage like any exit. Earlier exits (TP/SL on the debit, exit_at_dte, sessions
    before expiry) act on the near expiry. No rolling.

Put ratio spread (options-only or overlay on `ticker`): long 1 put at put_delta + short ratio_shorts puts (default 2)
further OTM on the same expiry, picked by select()'s wing rules (wing_mode 'delta': |delta| nearest wing_delta;
'width': wing_width below the long strike). The ratio lives in Leg.side (the short leg's side = -ratio_shorts), so
every `-side x price` sum (credit, marks, settlement, model cost, PM stress) carries it; per-contract counts (fees,
commissions, slippage, volume caps, impact, exposure) use |side| contracts per unit (leg_n(), n_contracts()).
  - Reg-T margin per unit: the put spread (long vs one short; long strike >= short: a debit spread, paid in full)
    + (ratio_shorts - 1) naked short puts at the standard formula (ratio_naked()); cash model: those cash-secured.
  - cost_bounds: [-width, +inf) (the extra short is naked). No rolling (no short main leg); early assignment skips
    it (multi-leg).

Call ratio spread: the mirror image. Long 1 call at call_delta + short ratio_shorts calls further OTM (higher strike)
on the same expiry, by the same wing rules (wing_width above the long strike). Same Leg.side / leg_n machinery.
  - Reg-T margin per unit: the call spread (long strike <= short: a debit spread, paid in full) + (ratio_shorts - 1)
    naked short calls (premium + max(20% S - OTM, 10% S)). Cash model: not allowed (problems(): the extra calls are
    naked, unlimited risk; ratio_naked() would make the requirement infinite).
  - cost_bounds: [-width, +inf). Upside loss is unlimited above the upper breakeven.

Box spreads (options-only or overlay on `ticker`; meant for SPX, European and cash-settled): a bull call spread K1/K2
plus a bear put spread K2/K1 on one expiry, worth exactly the width K2 - K1 at expiry whatever the close.
  - 'Long box spread' (lending: pay about width x discount now, receive the width at expiry): +C@K1 ('main'),
    -C@K2 ('wing'), +P@K2 ('main'), -P@K1 ('wing') (select()'s roles: a call's wing above its main, a put's below).
    'Short box spread' (borrowing): every side flipped.
  - strikes (box_pick(); the module owns every leg): among the strikes listed for both calls and puts of one option
    root on the expiry select() picked (after the chain's volume / price / IV filters), K1 = the one nearest
    S - wing_width / 2, K2 = the one above K1 nearest K1 + wing_width. wing_width is the box width in points;
    wing_mode / wing_delta / put_delta / call_delta / max_delta_miss don't apply. All four legs share one root: on a
    monthly date SPX (AM-settled) and SPXW (PM-settled) both list the expiry, and the root whose strikes land
    nearest the targets wins (then the most traded).
  - margin, every margin model (box_margin()): long = 100 x max(box value at the marks, 0) (a debit, paid in full);
    short = 100 x width (the aggregate exercise-price difference; the credit stays in cash). Not modeled: Cboe's 50%
    relief for European long boxes, and portfolio-margin risk relief (a stress test sees almost no risk in a box, so
    short-box sizing would explode).
  - cost_bounds (box_bounds()): long [-width, 0], short [0, width] (a box is worth between 0 and its width).
    max_loss_at_expiry needs no hook: every leg settles at intrinsic, so its grid gives debit - width (long) or
    width - credit (short), floored at 0.
  - expiry: the engine's multi-leg settlement (intrinsic per leg against the raw close) nets to the width; no shares
    move (put_assigned / called_away are for Short put / covered calls only).
  - early assignment: not modeled (the engine's rule skips multi-leg positions). On an American-style underlying (any
    ticker but an index in data.INDEX_UNDERLYINGS) the short legs could be assigned early: american_note() puts that
    caveat in the rules table, the config warnings and the overlay warnings.
  - problems(): wing_width > 0, no roll_on, no risk_pct sizing for a long box (its max loss is 0). TP / SL measure
    against the entry debit / credit, so they rarely trigger.
  - pricing (Config.box_pricing): 'rate' (default) models every fill and mark: r_box = the Treasury rate the engine
    uses at the box's DTE (r_at: the curve, or the 1M bill with rate_match 'short') + box_rate_spread_bps, one rate
    for both sides (a lender earns it, a borrower pays it); each leg is Black-Scholes at r_box, the engine's S and q,
    and its strike's IV (box_model(): the call and put of a strike share one IV, the mean of their own, so put-call
    parity holds per strike and the four legs sum to width x e^(-r_box T) for any S, q or IV). The bar closes only
    feed the IVs (display, greeks). Settlement is still intrinsic, exactly the width. fill_resolution 'minute' does
    not apply (intraday.make() is off). 'closes': the legs' bar closes, as for any structure (four asynchronous last
    trades: noisy debits and marks, DEBUGGING.md §4j).
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from . import bs

COLLAR = 'Collar'
CALENDAR = 'Calendar spread'
JADE = 'Jade lizard'
RATIO = 'Put ratio spread'
CALL_RATIO = 'Call ratio spread'
RATIOS = {RATIO, CALL_RATIO}
LONG_BOX = 'Long box spread'
SHORT_BOX = 'Short box spread'
BOXES = {LONG_BOX, SHORT_BOX}
BOX_PRICINGS = ['rate', 'closes']
BOX_SPREAD_BPS = (-500.0, 2000.0)       # box_rate_spread_bps limits
BOX_COSTS = {'commission': 0.65, 'fee_pct': 0.0, 'slippage_pct': 0.0}   # the builder's cost preset for a box
LEGS = {
    # portfolio mode only: one collar (short call + long put, same expiry) per 100 shares held
    COLLAR: [('C', -1, 'main'), ('P', 1, 'main')],
    # puts shown; calendar_kind 'call' swaps the kind (structure_legs())
    CALENDAR: [('P', -1, 'main'), ('P', 1, 'far')],
    # short put + call credit spread; core machinery only (select's delta/wing rules, Reg-T: the larger side's
    # requirement + the other side's premium). No upside risk when the credit >= the call spread width.
    JADE: [('P', -1, 'main'), ('C', -1, 'main'), ('C', 1, 'wing')],
    # long 1 put (put_delta) + short ratio_shorts puts further OTM (the wing rules); side -2 shown, structure_legs()
    # sets it to -ratio_shorts
    RATIO: [('P', 1, 'main'), ('P', -2, 'wing')],
    # long 1 call (call_delta) + short ratio_shorts calls further OTM (higher strike, the wing rules)
    CALL_RATIO: [('C', 1, 'main'), ('C', -2, 'wing')],
    # long box: +C@K1 / -C@K2 / +P@K2 / -P@K1 (box_pick(): K2 - K1 = wing_width); worth the width at expiry
    LONG_BOX: [('C', 1, 'main'), ('C', -1, 'wing'), ('P', 1, 'main'), ('P', -1, 'wing')],
    # short box: every side flipped
    SHORT_BOX: [('C', -1, 'main'), ('C', 1, 'wing'), ('P', -1, 'main'), ('P', 1, 'wing')],
}
RATIO_SHORTS_MAX = 5
COVERED = {COLLAR}
COLLAR_PUT_MODES = ['delta', 'zero_cost']
COLLAR_PUT_EXERCISE = ['cash', 'sell_shares']
CALENDAR_KINDS = ['put', 'call']
CALENDAR_STRIKES = ['atm', 'delta']
FAR_BELOW, FAR_ABOVE = 20, 30           # far chain DTE window around far_dte
MIN_GAP = 7                             # far expiry at least this many days after the near one


def register(structures: dict, covered: set) -> None:
    structures.update(LEGS)
    covered.update(COVERED)


def structure_legs(cfg, structures: dict) -> list:
    legs = structures[cfg.structure]
    if cfg.structure == CALENDAR:
        k = 'C' if cfg.calendar_kind == 'call' else 'P'
        return [(k, s, r) for _, s, r in legs]
    if cfg.structure in RATIOS:
        return [(k, -int(cfg.ratio_shorts) if s < 0 else s, r) for k, s, r in legs]
    return legs


def problems(cfg) -> list[str]:
    p = []
    for k, ok in (('collar_put_mode', COLLAR_PUT_MODES), ('collar_put_exercise', COLLAR_PUT_EXERCISE),
                  ('calendar_kind', CALENDAR_KINDS), ('calendar_strike', CALENDAR_STRIKES)):
        if getattr(cfg, k) not in ok:
            p.append(f"{k} must be one of: {', '.join(ok)}.")
    if cfg.structure == CALENDAR:
        if not (isinstance(cfg.far_dte, int) and cfg.target_dte + MIN_GAP <= cfg.far_dte <= 400):
            p.append(f'far_dte must be at least target_dte + {MIN_GAP} and at most 400 (the long leg\'s expiry).')
    n = cfg.ratio_shorts
    if not (isinstance(n, int) and not isinstance(n, bool) and 2 <= n <= RATIO_SHORTS_MAX):
        p.append(f'ratio_shorts must be a whole number from 2 to {RATIO_SHORTS_MAX} (short options per long one).')
    if cfg.structure == CALL_RATIO and cfg.margin_model == 'cash':
        p.append('A cash account cannot hold a Call ratio spread: its extra short calls are naked (unlimited loss above '
                 'the upper breakeven, so no cash amount secures them). Use the reg_t or pm margin model.')
    if cfg.structure in BOXES:
        w = cfg.wing_width
        if not (isinstance(w, (int, float)) and not isinstance(w, bool) and w > 0):
            p.append('wing_width is the box width (K2 − K1, in the underlying\'s points) and must be above 0.')
        if cfg.roll_on is not None:
            p.append(f'roll_on does not apply to a {cfg.structure} (it is held to expiry or closed whole): set it to '
                     'null.')
        if cfg.structure == LONG_BOX and cfg.sizing == 'risk_pct':
            p.append('risk_pct cannot size a Long box spread: bought under its width it has no loss at expiry (max '
                     'loss 0). Use bp_pct (the debit is the requirement) or fixed.')
    if cfg.box_pricing not in BOX_PRICINGS:
        p.append(f"box_pricing must be one of: {', '.join(BOX_PRICINGS)}.")
    b = cfg.box_rate_spread_bps
    if not (isinstance(b, (int, float)) and not isinstance(b, bool) and BOX_SPREAD_BPS[0] <= b <= BOX_SPREAD_BPS[1]):
        p.append(f'box_rate_spread_bps must be a number of basis points from {BOX_SPREAD_BPS[0]:g} to '
                 f'{BOX_SPREAD_BPS[1]:g} (added to the Treasury rate of a box priced at the rate).')
    return p


def box_rate(cfg) -> bool:
    """A box spread priced at the Treasury rate + spread (box_pricing 'rate')."""
    return cfg.structure in BOXES and cfg.box_pricing == 'rate'


def box_model(legs: list, S: float, T: float, r_box: float, q: float) -> tuple[list[float], dict]:
    """Box pricing 'rate': each leg's price per share (x Leg.mult) and the IV it used, Black-Scholes at r_box with one
    IV per strike (the mean of that strike's call and put IVs that are finite; 0.20 when neither is), so put-call
    parity per strike makes C K1 - C K2 + P K2 - P K1 = (K2 - K1) x e^(-r_box T) whatever S, q and the IVs.
    Returns (prices, {strike: iv})."""
    ivs = {}
    for k in {l.strike for l in legs}:
        v = [l.iv for l in legs if l.strike == k and l.iv == l.iv and l.iv > 0]
        ivs[k] = float(np.mean(v)) if v else 0.20
    px = bs.price(np.array([l.kind == 'C' for l in legs]), S, np.array([l.strike for l in legs], float), T, r_box, q,
                  np.array([ivs[l.strike] for l in legs], float))
    return [float(p) * l.mult for p, l in zip(np.atleast_1d(px), legs)], ivs


def pricing_note(structure: str, box_pricing: str, spread_bps: float, r_box: float | None = None) -> str | None:
    """The label every box result carries (rules table, Anatomy, preview); None for other structures."""
    if structure not in BOXES:
        return None
    if box_pricing == 'rate':
        at = f' ({r_box:.2%} on this session)' if r_box is not None and r_box == r_box else ''
        return (f'Priced at Treasury + {spread_bps:g} bps (modeled), not market closes{at}: every fill and mark is '
                'width × e^(−r_box·T), r_box = the Treasury rate at the box\'s days to expiry + the spread (each leg '
                'Black-Scholes at r_box, a strike\'s call and put at one IV); at expiry it settles at the width.')
    return ('Priced from the legs\' market closes: four last trades, often hours apart, so debits and marks are noisy '
            'and the P&L is not an interest rate (box_pricing \'rate\' models them at the Treasury rate).')


def american_note(cfg) -> str | None:
    """The early-assignment caveat for a box on an American-style underlying (None for other structures and for the
    index underlyings, which are European and cash-settled)."""
    if cfg.structure not in BOXES:
        return None
    from . import data
    if cfg.ticker in data.INDEX_UNDERLYINGS:
        return None
    return (f'{cfg.ticker} options are American-style: a box\'s short legs can be assigned early (a deep in-the-money '
            'put, a call before an ex-dividend date), which is not modeled (every box is held to its exit or '
            'expiry). Use SPX (European, cash-settled) for box spreads.')


def hooks_select(cfg) -> bool:
    return (cfg.structure == COLLAR and cfg.collar_put_mode == 'zero_cost') or cfg.structure == CALENDAR \
        or cfg.structure in BOXES


def owns(cfg, kind: str, role: str) -> bool:
    """Does this module pick the leg (instead of select()'s delta / wing rules)?"""
    if cfg.structure == COLLAR:
        return kind == 'P' and cfg.collar_put_mode == 'zero_cost'
    return cfg.structure == CALENDAR or cfg.structure in BOXES


def prepare(cfg, store, dates: list, entry_chain, structures: dict) -> dict:
    """Per-select() context: the calendar's far-expiry chain per entry session (one memoized query); a box's entry
    chain per session (the memoized frame select() already read) and its picks per (session, expiry)."""
    ctx = {}
    if cfg.structure in BOXES and dates:
        ch = entry_chain(cfg, store, dates)
        ctx['chain'] = dict(tuple(ch.groupby('trade_date'))) if len(ch) else {}
        ctx['box'] = {}
    if cfg.structure == CALENDAR and dates:
        from dataclasses import replace
        fc = replace(cfg, target_dte=int(cfg.far_dte), dte_min=max(int(cfg.far_dte) - FAR_BELOW, 0),
                     dte_max=int(cfg.far_dte) + FAR_ABOVE)
        far = entry_chain(fc, store, dates)
        ctx['far'] = dict(tuple(far.groupby('trade_date'))) if len(far) else {}
    return ctx


def far_rows(cfg, ctx: dict, d, exp, kind: str) -> pd.DataFrame | None:
    """The calendar's far expiry on session d: of the far chain's expiries at least MIN_GAP days after the near one,
    the one nearest far_dte (the earlier on a tie); its `kind` rows. None if there is none."""
    f = ctx.get('far', {}).get(d)
    if f is None:
        return None
    f = f[(f.kind == kind) & (f.expiration >= pd.Timestamp(exp) + pd.Timedelta(days=MIN_GAP))]
    if f.empty:
        return None
    e = f.assign(_k=(f.dte - cfg.far_dte).abs()).sort_values(['_k', 'expiration'], kind='stable').expiration.iloc[0]
    return f[f.expiration == e]


def box_pick(cfg, ctx: dict, d, exp):
    """The box on session d, expiry exp: ({(kind, strike): chain row} for its four legs plus 'K': (K1, K2)) or (None,
    skip reason); memoized per (d, exp) in ctx. Candidates are the strikes one option root lists for both calls and
    puts that session (rows that passed the chain's volume / price / IV filters; a contract with two bars that
    session, Cboe's overnight one and the regular one, keeps the regular one, the last by bar_date, as Store.paths()
    does). K1 = the candidate nearest S - wing_width / 2 (the lower on a tie), K2 = the candidate above K1 nearest
    K1 + wing_width. With several roots (SPX / SPXW on a monthly date) the one whose K1 and K2 land nearest those
    targets wins, then the larger summed volume of the four legs, then the root name: a box is one root's package
    (an AM- and a PM-settled leg would not net to the width)."""
    key = (pd.Timestamp(d), pd.Timestamp(exp))
    if key in ctx['box']:
        return ctx['box'][key]
    c = ctx['chain'].get(d)
    c = c[c.expiration == exp].drop_duplicates('contract', keep='last') if c is not None else None
    w = float(cfg.wing_width)
    best, why = None, f'no strike listed for both calls and puts on {pd.Timestamp(exp).date()}'
    for root, g in (c.groupby(c.contract.str[:-15], sort=True) if c is not None and len(c) else []):
        cs = dict(zip(g.strike[g.kind == 'C'], g.index[g.kind == 'C']))
        ps = dict(zip(g.strike[g.kind == 'P'], g.index[g.kind == 'P']))
        ks = np.array(sorted(set(cs) & set(ps)), float)
        if not len(ks):
            continue
        S = float(g.S.iloc[0])
        k1 = float(ks[np.argmin(np.abs(ks - (S - w / 2)))])
        up = ks[ks > k1]
        if not len(up):
            why = f'no strike above {k1:g} listed for both calls and puts ({root}, {pd.Timestamp(exp).date()})'
            continue
        k2 = float(up[np.argmin(np.abs(up - (k1 + w)))])
        idx = [cs[k1], cs[k2], ps[k2], ps[k1]]
        score = (abs(k1 - (S - w / 2)) + abs(k2 - k1 - w), -float(g.loc[idx, 'volume'].sum()), root)
        if best is None or score < best[0]:
            best = (score, g, k1, k2, cs, ps)
    if best is None:
        out = (None, why)
    else:
        _, g, k1, k2, cs, ps = best
        out = ({('C', k1): g.loc[cs[k1]], ('C', k2): g.loc[cs[k2]], ('P', k1): g.loc[ps[k1]],
                ('P', k2): g.loc[ps[k2]], 'K': (k1, k2)}, None)
    ctx['box'][key] = out
    return out


def box_of(legs: list):
    """(width per share, +1 long / -1 short) when legs are a box spread: four legs on two strikes K1 < K2 with C@K1 and
    P@K2 on one side and C@K2, P@K1 on the other, one contract each; None otherwise. The width carries Leg.mult (1
    unless the legs rolled into an adjusted root over a split)."""
    if len(legs) != 4:
        return None
    sides = {(l.kind, l.strike): l.side for l in legs}
    ks = sorted({l.strike for l in legs})
    if len(sides) != 4 or len(ks) != 2:
        return None
    lo, hi = ks
    s = sides.get(('C', lo))
    if s not in (1, -1) or sides.get(('C', hi)) != -s or sides.get(('P', hi)) != s or sides.get(('P', lo)) != -s:
        return None
    return (hi - lo) * legs[0].mult, s


def box_margin(legs: list) -> float | None:
    """Requirement per unit of a box spread under every margin model, dollars (None: not a box). Long: 100 x the
    box's value at the marks, floored at 0 (a debit, paid in full); short: 100 x the width (the aggregate
    exercise-price difference). No Cboe 50% long-box relief, no portfolio-margin relief."""
    b = box_of(legs)
    if b is None:
        return None
    w, s = b
    return 100.0 * max(sum(l.side * l.mark for l in legs), 0.0) if s > 0 else 100.0 * w


def box_bounds(legs: list):
    """cost_bounds for a box (cost to close per share): long [-width, 0], short [0, width]; None for anything else."""
    b = box_of(legs)
    if b is None:
        return None
    w, s = b
    return (-w, 0.0) if s > 0 else (0.0, w)


def pick_leg(cfg, ctx: dict, d, exp, kind: str, role: str, pool: pd.DataFrame, rows: list):
    """(chain row, None) or (None, skip reason)."""
    if cfg.structure in BOXES:              # the call's main leg sits at K1, the put's at K2; wings opposite
        bx, why = box_pick(cfg, ctx, d, exp)
        if bx is None:
            return None, why
        k1, k2 = bx['K']
        return bx[(kind, k1 if (kind == 'C') == (role == 'main') else k2)], None
    if cfg.structure == COLLAR:                                   # zero-cost put
        call = next(x for x in rows if x['kind'] == 'C')
        pool = pool[(pool.strike < pool.S) & (pool.strike < call['strike'])]
        if pool.empty:
            return None, 'no OTM put for the zero-cost collar'
        j = (pool.close - call['px']).abs().idxmin()
        return pool.loc[j], None
    f = far_rows(cfg, ctx, d, exp, kind)
    if f is None:
        return None, (f'no far {kind} expiry in [{cfg.far_dte - FAR_BELOW}, {cfg.far_dte + FAR_ABOVE}] DTE '
                      f'≥{MIN_GAP}d after {pd.Timestamp(exp).date()}')
    if role == 'main':      # calendar near leg: among the strikes both expiries list (volume filter on each)
        pool = pool[pool.strike.isin(set(f.strike))]
        if pool.empty:
            return None, f'no {kind} strike listed in both expiries'
        if cfg.calendar_strike == 'atm':
            return pool.loc[(pool.strike - pool.S).abs().idxmin()], None
        target = cfg.put_delta if kind == 'P' else cfg.call_delta
        miss = (pool.delta.abs() - target).abs()
        j = miss.idxmin()
        if miss[j] > cfg.max_delta_miss:
            return None, f'closest {kind} |delta| {abs(pool.delta[j]):.2f} (in both expiries) misses target {target:.2f}'
        return pool.loc[j], None
    return f.loc[(f.strike - rows[0]['strike']).abs().idxmin()], None   # far leg: the same strike


def leg_row(d, i, kind, side, role, r) -> dict:
    """select()'s pick row for a leg picked here (its own expiration: the far leg's differs)."""
    return {'entry_date': d, 'leg': i, 'kind': kind, 'side': side, 'role': role, 'contract': r.contract,
            'expiration': r.expiration, 'strike': r.strike, 'px': r.close, 'volume': r.volume, 'iv': r.iv,
            'delta': r.delta, 'S': r.S, 'r': r.r, 'q': r.q, 'dte': int(r.dte)}


def set_xdays(legs: list, expirations, exp) -> None:
    """Leg.xdays = days from the position's (near) expiry to the leg's own."""
    for l, e in zip(legs, expirations):
        l.xdays = int((pd.Timestamp(e) - pd.Timestamp(exp)).days)


def near_expiry_cost(legs: list, S: float) -> tuple[float, float]:
    """Calendar at the near expiry: (cost to close per share, gross premium for fees): the expiring legs at intrinsic
    against the raw close, the later legs at their mark."""
    v = [l.mark if l.xdays else (max(l.strike - S, 0.0) if l.kind == 'P' else max(S - l.strike, 0.0)) for l in legs]
    return sum(-l.side * x for l, x in zip(legs, v)), sum(v)


def far_value(l, S, r: float, q: float):
    """Black-Scholes value of a later leg when the near one expires (its IV held), for the preview payoff."""
    iv = l.iv if l.iv == l.iv else 0.3
    return bs.price(l.kind == 'C', S, l.strike, max(l.xdays, 0.5) / 365.0, r, q, iv)


def split_factor(u: pd.DataFrame, d0, d1) -> float:
    """Shares per pre-split share between sessions d0 and d1 (10.0 across NVDA's 2024-06-10 10:1 split), from the
    raw / total-return close ratio, which moves only by dividends otherwise; 1.0 when no split (or no data)."""
    try:
        f = (u.close[d0] / u.close_tr[d0]) / (u.close[d1] / u.close_tr[d1])
    except KeyError:
        return 1.0
    return float(f) if f == f and abs(np.log(f)) > 0.2 else 1.0


def collar_put(legs: list):
    """The collar's long put leg, or None."""
    return next((l for l in legs if l.kind == 'P' and l.side > 0), None)


def tp_basis(legs: list) -> float:
    """Collar take-profit / stop-loss basis: the short call's entry premium per share."""
    return sum(l.entry_px for l in legs if l.side < 0)


def is_calendar(legs: list) -> bool:
    return any(getattr(l, 'xdays', 0) for l in legs)


def model_T(legs: list, T):
    """_model_cost's T per leg for legs with later expiries (unchanged scalar otherwise)."""
    xd = [getattr(l, 'xdays', 0) for l in legs]
    return T + np.array(xd, float) / 365.0 if any(xd) else T


def floor_intrinsic(legs: list, S: float) -> None:
    """Calendar marks: a leg marked below its intrinsic value against today's raw close (a thin deep-ITM bar that
    last traded before a rally / sell-off) is raised to intrinsic, the no-arbitrage floor of an American option."""
    if S != S:
        return
    for l in legs:
        l.mark = max(l.mark, max(l.strike - S, 0.0) if l.kind == 'P' else max(S - l.strike, 0.0))


def leg_n(l) -> int:
    """Contracts of leg l per unit of its position (the ratio spread's short leg: ratio_shorts; 1 otherwise)."""
    return abs(l.side)


def n_contracts(legs: list) -> int:
    """Contracts per unit over all legs (commissions)."""
    return sum(abs(l.side) for l in legs)


def is_ratio(legs: list) -> bool:
    return any(abs(l.side) > 1 for l in legs)


def ratio_naked(s, lg, S: float, cash: bool) -> float:
    """Reg-T / cash requirement of a ratio side's extra short contracts (beyond the ones the long covers), dollars per
    unit: each one a naked short at the standard formula (cash: secured at 100 x strike); 0 when |short| <= |long|."""
    n = abs(s.side) - (abs(lg.side) if lg is not None else 0)
    if n <= 0:
        return 0.0
    if cash:
        return n * 100 * (s.strike if s.kind == 'P' else math.inf)
    otm = max(S - s.strike, 0.0) if s.kind == 'P' else max(s.strike - S, 0.0)
    return n * 100 * (s.mark + max(0.20 * S - otm, 0.10 * (s.strike if s.kind == 'P' else S)))


def legs_label(legs) -> str:
    """Ledger legs: '+P500 / -2P480' (the count shown only when a leg holds more than one contract per unit)."""
    return ' / '.join(f"{'-' if l.side < 0 else '+'}{abs(l.side) if abs(l.side) > 1 else ''}{l.kind}{l.strike:g}"
                      for l in legs)


def calendar_bounds(legs: list):
    """cost_bounds for a calendar (its width rule assumes one expiry): (-inf, 0]. A later American option is worth at
    least an earlier one at the same strike, so closing a long calendar never costs money; a day whose asynchronous
    leg closes say otherwise (thin deep-ITM bars in a crash) is clamped to 0 and counted as a clamped day. None for
    any other structure."""
    return (-np.inf, 0.0) if is_calendar(legs) else None
