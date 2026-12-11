"""Field metadata for every Config and PortfolioConfig field: the one place a setting's UI lives.

The web app's builder renders its steps from this (served as `fields` + `groups` by /api/meta), the assistant's
field guide reads `help` from it, and `check()` fails loudly when an engine field has neither an entry here nor a
HIDDEN entry with a reason (called by webapp/api.py at import and by `optlab.cli check`).

To put a new engine setting in the UI: add its entry to OPTION_FIELDS (or PORTFOLIO_FIELDS) and its key to one
section's `items` in GROUPS (or PF_GROUPS). Nothing else is needed for a plain widget; `custom` widgets need a
named override in webapp/frontend/src/components/builder/overrides.tsx.

Per field:
  label / short    the row label, and the short form used in summaries, diffs and sweep chips
  hint             one line under the label in the builder
  help             the full meaning (assistant prompt, builder tooltip); keep it one sentence or two
  widget           slider | number | select | segmented | toggle | nullable (off unless set) | text | list
                   | custom (a named frontend override renders it) | part (edited by `part_of`'s override)
  min max step scale suffix prefix unit int onDefault hardMin hardMax    numeric display (scale: 0.30 -> 30%)
  choices          [{value, label, help?}] for select / segmented (help shows under the control when picked)
  when             visibility rule (see below); sections take one too
  variants         [{when: rule, ...keys}]: the first variant whose rule holds overrides those keys in the builder
                   (wing_width becomes 'Box width' in points for a box spread)
  scope            'options' = hidden in the portfolio overlay (the portfolio owns it)
  bare             nullable: a number box instead of a slider; width: Tailwind width of the number box
  label_overlay    the label inside the portfolio overlay, when it differs

Visibility rules (JSON; a list = all of them):
  {'field': k, 'eq': v} | {'field': k, 'ne': v} | {'field': k, 'in': [...]} | {'field': k, 'set': True/False}
  {'legs': 'main_put' | 'main_call' | 'wing' | 'short'} | {'structure': [names]} | {'covered': True/False}
  {'scope': 'options' | 'overlay'} | {'all': [...]} | {'any': [...]} | {'not': rule}
"""
from __future__ import annotations

from dataclasses import fields

from . import engine, intraday, portfolio
from . import structures_ext as ext
from .engine import Config
from .portfolio import PortfolioConfig

STRUCTURE_HELP = {
    'Short put': 'Sell an out-of-the-money put. Profits if the stock stays above the strike; below it you own the '
                 'loss as if assigned.',
    'Short call': 'Sell an out-of-the-money call. Profits if the stock stays below the strike; the loss above it '
                  'is unlimited.',
    'Short strangle': 'Sell a put and a call. Profits while the stock stays between the strikes.',
    'Put credit spread': 'Sell a put, buy a lower put. Bullish; risk capped at the width minus the credit.',
    'Call credit spread': 'Sell a call, buy a higher call. Bearish; risk capped at the width minus the credit.',
    'Iron condor': 'A put credit spread plus a call credit spread. Profits in a range; risk capped.',
    'Long put': 'Buy a put. Profits on a drop; the most you can lose is the premium.',
    'Long call': 'Buy a call. Profits on a rally; the most you can lose is the premium.',
    'Put debit spread': 'Buy a put, sell a lower put. A cheaper bearish bet with capped profit.',
    'Call debit spread': 'Buy a call, sell a higher call. A cheaper bullish bet with capped profit.',
    'Covered call': 'Sell one call per 100 shares you hold, on every holding (or the ones you pick), each at its own '
                    '15-delta-style strike (portfolio mode). No extra margin; at expiry in the money the shares are '
                    'called away at the strike.',
    'Collar': 'Sell one call per 100 shares you hold and buy a put below on the same expiry (portfolio mode). The '
              'call pays for the put (zero_cost mode picks the put priced closest to the call); upside capped at the '
              'call strike, downside floored at the put strike.',
    'Calendar spread': 'Sell a near-expiry option and buy the same strike further out (puts or calls). Profits when '
                       'the stock stays near the strike while the near leg decays; closed when the near leg expires. '
                       'Risk is the net debit.',
    'Jade lizard': 'Sell a put and a call credit spread (wing above the call). With the total credit at least the '
                   'call spread width there is no upside risk; the downside is a short put\'s.',
    'Put ratio spread': 'Buy one put and sell two or more lower puts on the same expiry, often for a small '
                        'credit. Profits most at the short strike; above the long strike you keep the credit; below '
                        'the lower breakeven the extra short put loses like a naked put.',
    'Call ratio spread': 'Buy one call and sell two or more higher calls on the same expiry, often for a small '
                         'credit. Profits most at the short strike; below the long strike you keep the credit; above '
                         'the upper breakeven the extra short call loses like a naked call, without limit. Margin '
                         'account only (reg_t or pm).',
    'Long box spread': 'Lend: buy a call spread and a put spread over the same two strikes (box width apart) on one '
                       'expiry. It pays exactly the width at expiry whatever the index does, so the debit below the '
                       'width is the interest earned. Use SPX (European, cash-settled); daily option closes are '
                       'asynchronous, so marks and fills are noisy.',
    'Short box spread': 'Borrow: sell the box, collecting about the width less interest now and paying the full width at '
                        'expiry. Margin holds the whole width. Use SPX (European, cash-settled): on American options '
                        'a short leg can be assigned early, which is not modeled.',
}
BOXES = sorted(ext.BOXES)
NOT_BOX = {'not': {'structure': BOXES}}


def _f(label: str, short: str, widget: str, hint: str = '', help: str = '', **kw) -> dict:
    d = {'label': label, 'short': short, 'widget': widget}
    if hint:
        d['hint'] = hint
    if help:
        d['help'] = help
    d.update(kw)
    return d


def _ch(*pairs) -> list[dict]:
    """[(value, label[, help]), ...] -> choices."""
    out = []
    for p in pairs:
        c = {'value': p[0], 'label': p[1]}
        if len(p) > 2:
            c['help'] = p[2]
        out.append(c)
    return out


COVERED = {'covered': True}
NOT_COVERED = {'covered': False}
OPTIONS_ONLY = {'scope': 'options'}
ROLL_SET = {'field': 'roll_on', 'set': True}

# ------------------------------------------------------------------------------------------- options fields

OPTION_FIELDS: dict[str, dict] = {
    # header / bespoke places
    'ticker': _f('Underlying', 'ticker', 'custom', override='ticker',
                 help='option underlying symbol, e.g. SPY, QQQ, IWM, AAPL'),
    'start': _f('From', 'start', 'custom', override='date_range', scope='options',
                help='backtest start YYYY-MM-DD (option data starts 2024-02-01)'),
    'end': _f('To', 'end', 'part', part_of='start', scope='options', help='backtest end YYYY-MM-DD (data ends 2026-11-06)'),
    'structure': _f('Structure', 'structure', 'custom', override='structure',
                    help="option structure; 'Covered call' = portfolio mode only: one call per 100 shares on every "
                         'holding (options.cc_underlyings), each at its own delta-picked strike; hold to expiry '
                         "(exit_sessions_before_expiry 0) so shares can be called away; 'Collar' = the same plus a long "
                         "put per call on the same expiry (portfolio mode only); 'Calendar spread' = sell the near "
                         "expiry (target_dte), buy the same strike at far_dte; 'Put ratio spread' = buy 1 put at "
                         'put_delta, sell ratio_shorts (default 2) lower puts by the wing rules (wing_mode delta + '
                         "wing_delta for a delta pick); 'Call ratio spread' = buy 1 call at call_delta, sell "
                         'ratio_shorts higher calls by the same wing rules (naked extra calls: reg_t or pm only, '
                         "not a cash account); 'Long box spread' / 'Short box spread' = lend / borrow at the box rate: "
                         '+C K1 / -C K2 / +P K2 / -P K1 (short: flipped) with K2 - K1 = wing_width points, worth the '
                         'width at expiry; use SPX'),
    # strikes
    'put_delta': _f('Put |Δ|', 'put Δ', 'slider', 'Main put: strike with the closest |delta|',
                    'target |delta| of the main put leg as a fraction ("30 delta" = 0.30)',
                    min=0.03, max=0.7, step=0.01, hardMin=0.01, hardMax=0.99, when=[{'legs': 'main_put'}, NOT_BOX]),
    'call_delta': _f('Call Δ', 'call Δ', 'slider', 'Main call: strike with the closest delta',
                     'target |delta| of the main call leg as a fraction',
                     min=0.03, max=0.7, step=0.01, hardMin=0.01, hardMax=0.99, when=[{'legs': 'main_call'}, NOT_BOX]),
    'wing_mode': _f('Wing by', 'wing mode', 'segmented', help='how the protective wing strike is chosen (not used by '
                                                              'box spreads: wing_width is the box width)',
                    choices=_ch(('width', 'Width $'), ('delta', 'Delta')), when=[{'legs': 'wing'}, NOT_BOX]),
    'wing_width': _f('Wing width', 'wing $', 'slider', '$ beyond the main strike',
                     'wing distance from the main strike in $; Long / Short box spread: the box width K2 - K1 in points '
                     '(K1 = the strike listed for both calls and puts nearest close - width / 2, K2 = the one nearest '
                     'K1 + width; wing_mode is ignored)',
                     min=0.5, max=50, step=0.5, prefix='$', hardMax=500,
                     when={'any': [[{'legs': 'wing'}, {'field': 'wing_mode', 'eq': 'width'}], {'structure': BOXES}]},
                     variants=[{'when': {'structure': BOXES}, 'label': 'Box width', 'short': 'box width',
                                'hint': 'Points between the strikes (K2 − K1), centred on the close',
                                'min': 5, 'max': 250, 'step': 5, 'prefix': '', 'suffix': ' pts', 'hardMin': 0.5,
                                'hardMax': 2000}]),
    'wing_delta': _f('Wing |Δ|', 'wing Δ', 'slider', help='wing |delta| when wing_mode is delta',
                     min=0.01, max=0.5, step=0.01,
                     when=[{'legs': 'wing'}, {'field': 'wing_mode', 'eq': 'delta'}, NOT_BOX]),
    'collar_put_mode': _f('Put by', 'collar put', 'segmented',
                          help="Collar long put: 'delta' (default, |delta| closest to put_delta) or 'zero_cost' (the OTM "
                               'put whose premium is closest to the call\'s: "zero-cost collar")',
                          choices=_ch(('delta', 'Put |Δ|'), ('zero_cost', 'Zero cost'))),
    'collar_put_exercise': _f('Put ITM at expiry', 'collar exercise', 'segmented',
                              help="Collar put in the money at expiry: 'cash' (default, settled at intrinsic, shares kept) "
                                   "or 'sell_shares' (100 shares per collar sold at the put strike)",
                              choices=_ch(('cash', 'Cash'), ('sell_shares', 'Sell shares'))),
    'ratio_shorts': _f('Shorts per long', 'ratio', 'slider', 'Sold at the wing strike (Wing by width or delta); 2 = a 1x2',
                       'Put / Call ratio spread: short options per long one (default 2, max 5; "1x2" = 2, "1x3" = 3); '
                       'the shorts sit at the wing strike (wing_mode/wing_delta/wing_width): below the long put, above '
                       'the long call',
                       min=2, max=5, step=1, int=True, unit='×'),
    'box_pricing': _f('Prices', 'box pricing', 'segmented', 'Fills and marks of the four legs',
                      "Long / Short box spread: 'rate' (default: every fill and mark modeled at width x e^(-r_box T), "
                      'r_box = the Treasury rate at the box\'s days to expiry + box_rate_spread_bps; each leg '
                      "Black-Scholes at r_box, a strike's call and put at one IV) or 'closes' (the legs' market closes: "
                      'four asynchronous last trades, so debits and marks are noisy)',
                      choices=_ch(('rate', 'Treasury + spread', 'Modeled, not market closes: the box is worth width × '
                                                                'e^(−r_box·T) at every fill and mark, r_box = the '
                                                                'Treasury rate at its days to expiry + the spread; at '
                                                                'expiry it settles at the width.'),
                                  ('closes', 'Market closes', 'The four legs’ daily closes (last trades, often hours '
                                                              'apart): debits and marks are noisy, the P&L is not '
                                                              'a rate.')),
                      full=True),
    'box_rate_spread_bps': _f('Rate spread', 'box spread', 'number', 'bps over the Treasury rate (lender earns, '
                                                                     'borrower pays)',
                              'box_pricing rate: basis points added to the Treasury rate for both sides of a box '
                              '(default 0; e.g. 30 = Treasury + 0.30%)',
                              min=-100, max=300, step=1, suffix=' bps', hardMin=ext.BOX_SPREAD_BPS[0],
                              hardMax=ext.BOX_SPREAD_BPS[1], when={'field': 'box_pricing', 'eq': 'rate'}),
    'calendar_kind': _f('Legs', 'calendar legs', 'segmented', help="Calendar spread legs: 'put' (default) or 'call'",
                        choices=_ch(('put', 'Puts'), ('call', 'Calls'))),
    'calendar_strike': _f('Strike', 'calendar strike', 'segmented',
                          help="Calendar spread strike: 'atm' (default, nearest the close) or 'delta' (put_delta / call_delta)",
                          choices=_ch(('atm', 'ATM'), ('delta', 'Delta'))),
    'far_dte': _f('Far leg DTE', 'far DTE', 'slider', 'Long leg: same strike, expiry nearest this DTE',
                  'Calendar spread long (far) leg: expiry nearest this DTE (default 60), same strike as the near leg '
                  'sold at target_dte; both close when the near leg expires',
                  min=14, max=180, step=1, int=True, hardMax=400),
    # expiry and schedule
    'dte_min': _f('DTE window', 'min DTE', 'custom', override='dte_window', help='lowest acceptable days to expiry',
                  min=0, max=180, step=1, int=True),
    'dte_max': _f('Max DTE', 'max DTE', 'part', part_of='dte_min', help='highest acceptable days to expiry',
                  min=1, max=180, step=1, int=True),
    'target_dte': _f('Target DTE', 'target DTE', 'slider', 'The expiry nearest this wins', 'days to expiry to aim for',
                     min=0, max=180, step=1, int=True, hardMax=730, range_from=['dte_min', 'dte_max']),
    'monthly_only': _f('Monthly expirations only', 'monthlies only', 'toggle', help='use only monthly expiries'),
    'entry_freq': _f('Entry schedule', 'entry schedule', 'segmented', help='monthly = the session after each monthly expiry',
                     choices=_ch(('monthly', 'Monthly', 'Open on the session after each monthly expiry.'),
                                 ('weekly', 'Weekly', 'Open on the first session of each week.'),
                                 ('every_n', 'Every N', 'Open every N sessions.'),
                                 ('daily', 'Daily', 'Try to open every session (guard rails cap it).')),
                     full=True),
    'every_n': _f('N sessions', 'N', 'number', help='sessions between entries when entry_freq is every_n',
                  min=1, max=30, step=1, int=True, hardMax=250, when={'field': 'entry_freq', 'eq': 'every_n'}),
    'min_volume': _f('Min volume per leg', 'min vol', 'number', 'Contracts traded on the entry day',
                     'contracts traded per leg on the entry day', min=0, max=1000, step=1, int=True, hardMax=1e6),
    'max_delta_miss': _f('Max |Δ| miss', 'Δ miss', 'slider', 'Skip the entry if the closest strike misses by more',
                         'skip the entry if the closest |delta| misses the target by more', min=0, max=0.25, step=0.01,
                         when=NOT_BOX),
    # exits
    'take_profit_pct': _f('Take profit', 'TP', 'nullable', '% of entry premium',
                          'close at this % of the entry premium captured (50 = 50%); null = off',
                          min=5, max=300, step=5, suffix='%', onDefault=50, hardMax=10000),
    'stop_loss_pct': _f('Stop loss', 'SL', 'nullable', '% of entry premium',
                        'close when the loss reaches this % of the entry premium (200 = 2x); null = off',
                        min=25, max=500, step=25, suffix='%', onDefault=200, hardMax=10000),
    'trailing_stop_pct': _f('Trailing stop', 'trail', 'nullable', 'Give back this % of the entry premium from the best P&L',
                            "close a position when its P&L per share falls this fraction of the entry premium below "
                            'its best since entry (from 0, so it also stops a loss); null = off',
                            min=0.05, max=2, step=0.05, scale=100, suffix='%', onDefault=0.5, hardMin=0.01, hardMax=10),
    'trigger': _f('Trigger on', 'trigger', 'segmented', 'Intraday fills at the level, or the open on a gap',
                  'check take profit / stop loss at the close or intraday',
                  choices=_ch(('close', 'Daily close'), ('intraday', 'Intraday high/low')), full=True),
    'exit_sessions_before_expiry': _f('Close N sessions before expiry', 'close before exp', 'slider', '0 = hold to expiry',
                                      'close this many sessions before expiry; 0 = hold to expiry',
                                      min=0, max=10, step=1, int=True, hardMax=100),
    'exit_at_dte': _f('Close at DTE ≤', 'exit DTE', 'nullable', help='close once days to expiry <= this; null = off',
                      min=0, max=60, step=1, int=True, onDefault=21, hardMax=365),
    'max_hold_days': _f('Max holding days', 'max hold', 'nullable', help='close after this many days; null = off',
                        min=1, max=180, step=1, int=True, onDefault=30, hardMax=1000),
    'exit_on_breach': _f('Close on strike breach', 'strike breach', 'toggle', 'When the stock closes through a short strike',
                         'close when the underlying closes through a short strike'),
    'mark_missing': _f('Stale marks', 'stale marks', 'segmented', 'How to mark a leg that did not trade that day',
                       'mark a leg without a bar at its last price or a model price',
                       choices=_ch(('last', 'Last trade'), ('model', 'Model price')), full=True),
    # rolling
    'roll_on': _f('Roll', 'roll', 'segmented', 'Buy back and re-open the same structure at that close; after take profit / stop loss',
                  "rolling (credit structures): null (off), 'tested' (the stock closes through a short strike, or a "
                  "short leg's |delta| > roll_delta), 'dte' (calendar DTE <= roll_dte) or 'both': at that close buy the "
                  'position back and open the same structure by the normal selection ("roll", "roll down and out")',
                  choices=_ch((None, 'Off'), ('tested', 'When tested'), ('dte', 'At DTE'), ('both', 'Both')), full=True),
    'roll_delta': _f('Also when |Δ| exceeds', 'roll Δ', 'nullable', 'off = strike breach only',
                     "roll_on 'tested': also roll when a short leg's |delta| exceeds this (e.g. 0.35; above the target "
                     'delta); null = strike breach only',
                     min=0.2, max=0.7, step=0.01, onDefault=0.35, hardMin=0.01, hardMax=0.99,
                     when={'field': 'roll_on', 'in': ['tested', 'both']}),
    'roll_dte': _f('Roll at DTE ≤', 'roll DTE', 'number', 'calendar days',
                   "roll_on 'dte': roll once calendar days to expiry <= this (default 21; below target_dte)",
                   min=0, max=45, step=1, int=True, hardMax=365, when={'field': 'roll_on', 'in': ['dte', 'both']}),
    'roll_out_dte': _f('Roll out by', 'roll out', 'number', 'extra days on the new DTE target',
                       "a roll's new position targets this many more days to expiry (DTE window shifted too; default 0)",
                       min=0, max=60, step=1, int=True, suffix=' days', hardMax=365, when=ROLL_SET),
    'roll_for_credit': _f('Only for a credit', 'roll for credit', 'toggle', 'New premium ≥ buy-back cost',
                          'roll only when the new premium >= the buy-back cost; otherwise roll_fallback', when=ROLL_SET),
    'roll_fallback': _f('When a roll can’t happen', 'roll fallback', 'segmented',
                        'Credit rule, no qualifying contract or volume cap',
                        "a roll that can't happen: 'hold' (keep the position, retry next close) or 'close'",
                        choices=_ch(('hold', 'Hold and retry'), ('close', 'Close')), when=ROLL_SET),
    'max_rolls': _f('Max rolls per position', 'max rolls', 'nullable', help='rolls per original position (null = no cap)',
                    min=1, max=10, step=1, int=True, onDefault=2, hardMax=1000, when=ROLL_SET),
    'roll_qty': _f('Roll size', 'roll size', 'segmented',
                   help="contracts of a roll's new position: 'same' (as closed) or 'resize' (normal sizing on current equity)",
                   choices=_ch(('same', 'Same contracts'), ('resize', 'Re-size')), when=ROLL_SET),
    # size and margin
    'capital': _f('Starting capital', 'capital', 'number', help='starting account in $', min=1000, max=10_000_000,
                  step=10_000, prefix='$', int=True, hardMax=1e10, width='w-36', scope='options'),
    'margin_model': _f('Margin model', 'margin model', 'segmented', help='reg_t, cash (secured), or pm (portfolio margin)',
                       choices=_ch(('reg_t', 'Reg-T', 'Naked: premium + max(20%·S − OTM, 10%·K) per share. Spreads: max '
                                                      'loss. Recomputed daily.'),
                                   ('cash', 'Cash', 'Short puts: 100 × strike held in cash. Naked calls not allowed. '
                                                    'Spreads: max loss.'),
                                   ('pm', 'Portfolio stress', 'Worst loss over a ± stress move of the stock '
                                                              '(Black-Scholes at current IVs).')),
                       full=True, scope='options'),
    'pm_move': _f('Stress move ±', 'stress', 'slider', 'PM requirement, and risk sizing of undefined-risk trades',
                  'portfolio-margin stress move as a fraction',
                  min=0.03, max=0.5, step=0.01, scale=100, suffix='%', hardMin=0.01, hardMax=0.9, scope='options',
                  when={'any': [{'field': 'margin_model', 'eq': 'pm'}, {'field': 'sizing', 'eq': 'risk_pct'}]}),
    'sizing': _f('Sizing', 'sizing', 'segmented',
                 help='bp_pct = share of buying power per trade, fixed = fixed_qty contracts, risk_pct = share of equity '
                      'at max loss',
                 choices=_ch(('bp_pct', '% of BP'), ('fixed', 'Fixed'), ('risk_pct', '% risk')), full=True,
                 when=NOT_COVERED),
    'bp_pct': _f('Buying power per trade', 'BP %', 'slider', 'floor(share × equity / requirement per contract)',
                 'fraction of buying power per trade (0.30 = 30%)', label_overlay='Share of margin excess per trade',
                 min=0.01, max=1, step=0.01, scale=100, suffix='%', hardMax=5,
                 when=[NOT_COVERED, {'field': 'sizing', 'eq': 'bp_pct'}]),
    'fixed_qty': _f('Contracts per trade', 'contracts', 'number', help='contracts per trade when sizing is fixed',
                    min=1, max=50, step=1, int=True, hardMax=10000, when=[NOT_COVERED, {'field': 'sizing', 'eq': 'fixed'}]),
    'risk_pct': _f('Max loss per trade', 'risk %', 'slider', '% of equity at max loss (stress loss if unlimited)',
                   'fraction of equity risked per trade when sizing is risk_pct (0.02 = 2%)',
                   min=0.005, max=0.2, step=0.005, scale=100, suffix='%', hardMax=1,
                   when=[NOT_COVERED, {'field': 'sizing', 'eq': 'risk_pct'}]),
    'max_contracts': _f('Cap contracts per trade', 'max qty', 'nullable', help='cap on contracts per trade; null = none',
                        min=1, max=100, step=1, int=True, onDefault=10, hardMax=100000, bare=True),
    'premium': _f('Premium collected', 'premium', 'segmented',
                  help="what happens to option P&L: 'reinvest' (stays in the account, % sizing compounds it), "
                       "'money_market' (each closed trade's net premium is swept to a money market earning the T-bill, "
                       "not used for sizing), 'pool' (same money market, but it funds an extra contract whenever it "
                       "covers one contract's margin requirement)",
                  choices=_ch(('reinvest', 'Reinvest', 'Option P&L stays in the account, so % sizing grows with it.'),
                              ('money_market', 'Money market',
                               'Each closed trade’s net premium moves to a money market earning the 1-month T-bill. '
                               'Sizing ignores it. Losses draw on it first, and later premium refills capital before '
                               'sweeping again.'),
                              ('pool', 'Pool',
                               'Premium builds up in a money market earning the 1-month T-bill. Each time it holds one '
                               'more contract’s full margin requirement, that contract is added on top of your normal '
                               'size.')),
                  full=True),
    # covered calls
    'cc_round_lots': _f('Complete round lots from cash', 'round lots', 'toggle',
                        'Each entry date, buy holdings up to their next 100 shares with free cash (no loan, no sales); '
                        'rebalances keep them',
                        'covered call: true = on each entry date buy every covered holding up to its next round lot '
                        '(100 shares) from free cash (never a loan or a sale), cheapest first, and rebalances keep '
                        '100 x open calls per holding ("accumulate 100 shares", "complete round lots")'),
    'called_away': _f('Shares called away', 'called away', 'segmented',
                      help="covered call assigned at expiry: 'rebuy' (default: buy the shares back at the next close with "
                           "free cash only, never borrowing; the rest later), 'rebuy_margin' (buy all back at the next "
                           "close, borrowing if needed) or 'cash' (keep the proceeds; only a scheduled or drift "
                           'rebalance reinvests)',
                      choices=_ch(('rebuy', 'Rebuy: cash',
                                   'In the money at expiry, the shares go at the strike; at the next close the same number '
                                   'is bought back, but only as many as free cash pays for (never on margin). The rest is '
                                   'retried on entry dates until a scheduled rebalance.'),
                                  ('rebuy_margin', 'Rebuy: margin',
                                   'In the money at expiry, the shares go at the strike; all of them are bought back at '
                                   'the next close, borrowing on margin if the cash falls short.'),
                                  ('cash', 'Keep cash',
                                   'In the money at expiry, the shares go at the strike and the cash stays until a '
                                   'scheduled or drift rebalance.')),
                      full=True),
    'cc_reenter_after_rebuy': _f('Re-enter after rebuy', 're-enter after rebuy', 'toggle',
                                 'Sell a new call the day the shares are bought back, instead of waiting for the next '
                                 'entry date',
                                 'covered call (default true): on the day called-away shares are bought back, sell a new '
                                 'call on that holding right away instead of waiting for the next scheduled entry date; '
                                 'false = wait. Ignored with called_away cash',
                                 when={'field': 'called_away', 'ne': 'cash'}),
    'min_strike_vs_basis': _f('Strike at least', 'strike ≥ basis', 'nullable', '% above the cost basis per share (0 = at basis)',
                              'covered call only: never sell a call struck below cost basis x (1 + this); 0 = at the '
                              'basis, 0.05 = 5% above; null = off',
                              min=0, max=0.2, step=0.01, scale=100, suffix='%', onDefault=0, hardMin=-0.5, hardMax=1),
    'basis_mode': _f('Cost basis', 'basis', 'segmented',
                     help="covered call cost basis: 'cost' (average price paid per share incl. DRIP buys) or "
                          "'net_premium' (minus the calls' realized net premium per share)",
                     choices=_ch(('cost', 'Price paid', 'Basis = average price paid per share, including trading costs '
                                                        'and dividend reinvestment.'),
                                 ('net_premium', 'Net of premium', 'Basis = average price paid per share (with costs '
                                                                   'and reinvested dividends), minus the calls’ realized '
                                                                   'net premium per share.')),
                     full=True, when={'field': 'min_strike_vs_basis', 'set': True}),
    'below_basis': _f('Below the basis', 'below basis', 'segmented',
                      help="covered call, target strike below the basis floor: 'next_strike' (lowest listed strike at "
                           "or above it) or 'skip' (no call that cycle)",
                      choices=_ch(('next_strike', 'Next strike up', 'A target strike below it moves up to the lowest '
                                                                    'listed strike at or above it (same expiry).'),
                                  ('skip', 'Skip', 'A target strike below it skips that entry.')),
                      full=True, when={'field': 'min_strike_vs_basis', 'set': True}),
    # portfolio-overlay scope (PfSteps' bespoke CoveredScope / PutScope)
    'cc_underlyings': _f('Write calls on', 'covered holdings', 'custom', override='covered_scope',
                         help="covered call: which holdings get calls: 'all' (default, every holding with weight > 0) or a "
                              'list of holding symbols, e.g. ["AAPL","MSFT"]; options.ticker is ignored for a covered '
                              'call. A holding under 100 shares gets no call'),
    'put_underlyings': _f('Sell puts on', 'put holdings', 'custom', override='put_scope',
                          help="Short put in portfolio mode: 'none' (default, puts on options.ticker only), 'all' (a put "
                               'book on every holding with weight > 0) or a list of holding symbols ("sell puts on each '
                               'holding", "wheel the basket")'),
    'put_assigned': _f('Take assignment', 'put assignment', 'custom', override='put_scope',
                       help="Short put in the money at expiry: 'cash' (default, settled at intrinsic) or 'hold' "
                            '(assigned: 100 shares per contract bought at the strike into that holding and held); hold '
                            'needs exit_sessions_before_expiry 0',
                       choices=_ch(('cash', 'Cash'), ('hold', 'Hold'))),
    'put_buy_holdings': _f('Start in cash', 'buy holdings', 'custom', override='put_scope',
                           help='with put_underlyings (default true): false = start in cash, the holdings only name the '
                                'put universe; stock comes only from assigned puts and is never rebalanced ("start in '
                                'cash", "only own stock through assignment")'),
    'bp_split': _f('Split buying power', 'bp split', 'custom', override='put_scope',
                   help="bp_pct sizing over several underlyings: 'none' (default, each entry uses the full bp_pct), "
                        "'equal' (bp_pct / N each) or 'weight' (bp_pct x holding weight / sum of weights)",
                   choices=_ch(('none', 'Full each'), ('equal', 'Equal'), ('weight', 'By weight'))),
    # guard rails: exposure
    'max_bp_util': _f('Max buying power in use', 'BP cap', 'slider', 'No new entries above this',
                      'max share of buying power in use (0-1)', min=0.05, max=1, step=0.05, scale=100, suffix='%'),
    'max_open': _f('Max open positions', 'max open', 'nullable', help='max open positions; null = no cap',
                   min=1, max=20, step=1, int=True, onDefault=3, hardMax=1000, bare=True),
    'max_name_exposure': _f('Max exposure per name', 'name cap', 'nullable', 'Stock + short-put notional, % of equity',
                            'cap stock value + short-put notional (strike x 100 x contracts) per underlying at this '
                            'fraction of equity; new put entries are sized down or skipped ("concentration limit"); '
                            'null = off',
                            min=0.05, max=1, step=0.05, scale=100, suffix='%', onDefault=0.3, hardMin=0.01, hardMax=10),
    'max_sector_exposure': _f('Max exposure per sector', 'sector cap', 'nullable', "Same, summed over the sector's names",
                              'the same cap summed over every underlying in the entry\'s sector (Yahoo sector from '
                              'security_master, else SEC SIC, else the name is its own sector): stock value + short-put '
                              'notional of all of them, incl. this entry, <= this fraction of equity; entries are sized '
                              'down or skipped ("sector limit"); applied after max_name_exposure; null = off',
                              min=0.05, max=1, step=0.05, scale=100, suffix='%', onDefault=0.4, hardMin=0.01, hardMax=10),
    'dd_pause_pct': _f('Pause entries in drawdown', 'DD pause', 'nullable', 'While drawdown exceeds this %',
                       'no new entries while the drawdown exceeds this %; null = off',
                       min=1, max=60, step=1, suffix='%', onDefault=20),
    # guard rails: entry filters
    'min_credit': _f('Min net credit', 'min credit', 'number', 'Per share', 'min net premium per share to enter',
                     min=0, max=10, step=0.05, prefix='$', hardMax=1000),
    'iv_min': _f('Min IV', 'IV min', 'nullable', 'Main legs', 'enter only when IV >= this fraction; null = off',
                 min=0, max=1.5, step=0.01, scale=100, suffix='%', onDefault=0.1, hardMax=10),
    'iv_max': _f('Max IV', 'IV max', 'nullable', 'Main legs', 'enter only when IV <= this fraction; null = off',
                 min=0, max=1.5, step=0.01, scale=100, suffix='%', onDefault=0.6, hardMax=10),
    'trend_sma': _f('Trend filter', 'SMA', 'nullable', 'Enter only above the N-session SMA',
                    'enter only when the close is above its n-session SMA; null = off',
                    min=2, max=300, step=1, int=True, onDefault=200, hardMax=2000, bare=True),
    'avoid_earnings': _f('Avoid earnings', 'earnings', 'toggle', 'Skip entries with earnings before expiry',
                         'skip entries with earnings before expiry'),
    # guard rails: market regime
    'vix_min': _f('VIX range', 'VIX min', 'custom', 'VIX close on the entry session',
                  'enter only when the VIX close is >= this (VIX points, e.g. 15); null = off', override='range_guard',
                  pair='vix_max', min=10, max=50, step=0.5, onDefault=15, hardMin=1, hardMax=150),
    'vix_max': _f('Max VIX', 'VIX max', 'part', help='enter only when the VIX close is <= this (VIX points); null = off',
                  part_of='vix_min', min=10, max=50, step=0.5, onDefault=30, hardMin=1, hardMax=150),
    'require_contango': _f('Require contango', 'contango', 'toggle', 'VIX below VIX3M (calm term structure)',
                           'enter only when VIX < VIX3M (contango)'),
    'vix_pct_max': _f('VIX percentile cap', 'VIX pct cap', 'nullable', 'Skip when VIX is above this 1-year percentile',
                      "skip entries when VIX's 1-year percentile (0-100) is above this; null = off",
                      min=5, max=100, step=5, unit='pct', onDefault=80, hardMin=0),
    'iv_rank_min': _f('IV rank range', 'IVR min', 'custom', '1-year IV rank; skips when it is missing',
                      "enter only when the underlying's 1-year IV rank (0-100) is >= this; missing rank = skip; null = off",
                      override='range_guard', pair='iv_rank_max', min=0, max=100, step=5, onDefault=30),
    'iv_rank_max': _f('Max IV rank', 'IVR max', 'part',
                      help="enter only when the underlying's 1-year IV rank (0-100) is <= this; null = off",
                      part_of='iv_rank_min', min=0, max=100, step=5, onDefault=80),
    'iv_rv_min': _f('Min IV over realized', 'IV-RV min', 'nullable', 'IV30 minus 20-session realized vol',
                    "enter only when the underlying's 30-day IV minus its 20-session realized vol is >= this "
                    '(vol points); missing = skip; null = off',
                    min=-0.1, max=0.2, step=0.01, scale=100, suffix=' pts', onDefault=0.02, hardMin=-1, hardMax=1),
    'avoid_events': _f('Avoid macro events', 'macro events', 'custom', 'Skip the entry when a release falls in the window',
                       'macro releases to avoid: a list of FOMC, CPI, NFP (or a comma-separated string); [] = off',
                       override='event_guard'),
    'event_window': _f('Event window', 'event window', 'part', part_of='avoid_events',
                       help="'before_expiry' (no listed release between entry and expiry) or N (none in the next N sessions)"),
    # guard rails: drawdown stop and margin calls
    'margin_call': _f('On a margin call', 'margin call', 'segmented', 'Requirement above equity',
                      'liquidate or flag on a margin call',
                      choices=_ch(('liquidate', 'Liquidate'), ('flag', 'Flag only')), full=True, scope='options'),
    'portfolio_dd_stop': _f('Drawdown stop', 'DD stop', 'nullable', 'Flatten every option once drawdown from the peak exceeds this',
                            'drawdown from the peak above this fraction (0.25 = 25%) closes every option position (and '
                            'with dd_stop_scope all, sells the stock), then pauses entries until dd_resume ("max drawdown '
                            'stop", "kill switch"); null = off',
                            min=0.05, max=0.6, step=0.01, scale=100, suffix='%', onDefault=0.25, hardMin=0.01, hardMax=0.99),
    'dd_stop_scope': _f('Stop closes', 'DD stop scope', 'segmented',
                        help="'options' (default: flatten options only, keep stock) or 'all' (also sell the stock, no "
                             'rebalances while paused)',
                        choices=_ch(('options', 'Options only'), ('all', 'Options and stock')), full=True,
                        when={'field': 'portfolio_dd_stop', 'set': True}),
    'dd_resume': _f('Resume after', 'DD resume', 'number', '≥ 1: sessions; below 1: drawdown back under this fraction',
                    'after a drawdown stop: a whole number >= 1 = resume entries after that many sessions (default 21); '
                    'a fraction < 1 = resume when the drawdown from the old peak is back under it',
                    min=0.01, max=252, step=0.01, hardMin=0.01, hardMax=2520, when={'field': 'portfolio_dd_stop', 'set': True}),
    'maint_rate': _f('Stock maintenance rate', 'maint rate', 'nullable', 'Of long stock value; off = the margin model’s',
                     'stock maintenance requirement as a fraction of long stock value (Reg-T default 0.25; e.g. 0.30 '
                     'for a stricter broker); null = the margin model\'s ("house maintenance", "30% maintenance")',
                     min=0.1, max=1, step=0.01, scale=100, suffix='%', onDefault=0.3, hardMin=0.01, hardMax=1, bare=True),
    'margin_buffer': _f('Margin call buffer', 'margin buffer', 'number', 'Call only above equity × (1 + buffer)',
                        'margin call only when requirement > equity x (1 + this) (LEAN margin buffer); 0 = default',
                        min=0, max=0.5, step=0.01, scale=100, suffix='%', hardMax=0.99),
    'liquidation_order': _f('Liquidate first', 'liquidation order', 'select', 'What a margin call closes first',
                            "what a margin call closes first: 'largest_req' (default: options by requirement, then "
                            "stock pro rata), 'least_profitable' (LEAN: every option and stock holding by unrealized "
                            "P&L, worst first), 'stock_first' (stock pro rata, then options) or 'options_first' "
                            '(options by P&L worst first, then stock)',
                            choices=_ch(('largest_req', 'Largest requirement, then stock'),
                                        ('least_profitable', 'Least profitable first'),
                                        ('stock_first', 'Stock first, then options'),
                                        ('options_first', 'Options (worst P&L), then stock'))),
    'liquidate_to': _f('Liquidate down to', 'liquidate to', 'nullable', 'Requirement ÷ equity after a call; off = just compliant',
                       'after a margin call, liquidate until requirement <= this x equity (e.g. 0.9 leaves 10% '
                       'headroom); null = just back to compliance',
                       min=0.5, max=1, step=0.05, scale=100, suffix='%', onDefault=0.9, hardMin=0.01, hardMax=1),
    'margin_warn_pct': _f('Margin warning at headroom ≤', 'margin warn', 'nullable', 'Logs a warning event (LEAN: 5%)',
                          "'margin warning' event (and stat margin_warnings) when headroom (equity - requirement) / "
                          'equity falls to this or below without a call (LEAN: 0.05); null = off',
                          min=0.01, max=0.5, step=0.01, scale=100, suffix='%', onDefault=0.05, hardMin=0.001,
                          hardMax=0.99, bare=True),
    # costs
    'fee_pct': _f('Fee per fill', 'fee', 'number', '% of premium (commission + half-spread proxy)',
                  'fee as a fraction of premium per fill', min=0, max=0.05, step=0.001, scale=100,
                  suffix='% of premium', hardMax=0.5),
    'commission': _f('Commission', 'comm', 'number', '$ per contract per leg', '$ per contract per leg per fill',
                     min=0, max=5, step=0.05, prefix='$', suffix='/contract/leg', hardMax=100),
    'slippage_pct': _f('Slippage', 'slip', 'number', '% of option price', 'fraction of the option price lost per fill',
                       min=0, max=0.1, step=0.005, scale=100, suffix='% of price', hardMax=0.5),
    'max_volume_pct': _f('Cap fills at a share of volume', 'vol cap', 'nullable',
                         'entries and exits; the rest of an exit retries next close',
                         'volume-aware fills: cap each entry and each exit fill at this fraction (0-1) of the leg\'s '
                         'traded volume that day (several legs: the thinnest); the rest of an exit stays open and '
                         'retries at the next close; expiry always settles; null = off ("liquidity cap", "realistic '
                         'size")',
                         min=0.01, max=0.5, step=0.01, scale=100, suffix='% of bar volume', onDefault=0.1, hardMin=0.001,
                         hardMax=1),
    'impact_coef': _f('Market impact', 'impact', 'number', '× price × √(contracts / bar volume), per leg; 0 = off',
                      'market impact, against you, per leg and fill: impact_coef x option price x sqrt(contracts / bar '
                      'volume), on top of slippage_pct; 0 = off (0.1 is a typical start)',
                      min=0, max=1, step=0.05, hardMax=10),
    'early_assignment': _f('Early assignment', 'early assignment', 'segmented',
                           help="'off' (default: short options are assigned only at expiry) or 'rule': a short put/call "
                                'within early_assign_dte sessions of expiry and at least early_assign_itm in the money is '
                                'assigned at that close when its extrinsic value is below the next-day dividend (calls) '
                                'or the carry K x r x days / 365 (puts)',
                           choices=_ch(('off', 'At expiry only'), ('rule', 'Rule (dividend / carry)')), full=True),
    'early_assign_dte': _f('Within N sessions of expiry', 'assign DTE', 'number', 'Rule window (LEAN: 4)',
                           'early_assignment rule: sessions to expiry (default 4)',
                           min=0, max=30, step=1, int=True, hardMax=365, when={'field': 'early_assignment', 'eq': 'rule'}),
    'early_assign_itm': _f('In the money by at least', 'assign ITM', 'number', 'Share of the strike (LEAN: 5%)',
                           'early_assignment rule: minimum in-the-money share of the strike (default 0.05)',
                           min=0, max=0.5, step=0.01, scale=100, suffix='%', hardMax=1,
                           when={'field': 'early_assignment', 'eq': 'rule'}),
    'interest_on_cash': _f('Interest on idle cash', 'cash interest', 'toggle', 'Earns the 1-month T-bill rate',
                           'idle cash earns the 1M T-bill rate', scope='options'),
    'rate_match': _f('Option pricing rate', 'rate', 'segmented',
                     help="Black-Scholes rate: 'expiry' (default; Treasury curve interpolated to each option's days to "
                          "expiry) or 'short' (the 1M bill for every option)",
                     choices=_ch(('expiry', 'Match expiry', 'Deltas and IVs use the Treasury rate for each option’s own '
                                                            'time to expiry, from that day’s yield curve.'),
                                 ('short', '1-month bill', 'Deltas and IVs use the 1-month T-bill for every option, '
                                                           'whatever its expiry.')),
                     full=True),
    'pricing_model': _f('Pricing model', 'pricing', 'segmented', 'IV and delta for strike selection and model marks',
                        "IV and delta for contract selection and model marks: 'bs' (default, European Black-Scholes with "
                        "a continuous yield) or 'binomial' (American CRR tree with discrete projected dividends; "
                        '"American pricing")',
                        choices=_ch(('bs', 'Black-Scholes', 'European Black-Scholes with a continuous trailing dividend '
                                                            'yield.'),
                                    ('binomial', 'American (binomial)', 'American CRR tree with discrete dividends '
                                                                        'projected from the last one paid (index '
                                                                        'underlyings keep the continuous yield). Slower.')),
                        full=True),
    'split_handling': _f('Options over a split', 'splits', 'segmented', 'An option open across a stock split',
                         "an option open over a split: 'roll' (default, becomes its adjusted successor contract on "
                         "the ex-date, e.g. 1 NVDA P880 -> 10 x P88 on 2024-06-10) or 'stale' (keeps its old symbol: "
                         'stale marks, and it settles against the post-split close at the OLD strike, so a short put '
                         'held over a 10:1 split is assigned as if the stock had crashed 90%; for reproducing old runs)',
                         choices=_ch(('roll', 'Roll to successor', 'On the ex-date it becomes its successor contract '
                                                                   '(lake.option_split_successors); none traded = closed '
                                                                   'at its last pre-split mark. Default.'),
                                     ('stale', 'Keep old contract', 'The option keeps its old symbol: stale marks, '
                                                                    'settled against the post-split close at the old '
                                                                    'strike (wrong across a split; old runs only).')),
                         full=True),
    # [intraday] fill timing on 1-minute bars (optlab/intraday.py)
    'fill_resolution': _f('Fill at', 'fills', 'segmented', 'Minute: entries and scheduled exits at a time of day',
                          "'daily' (default: every fill at the session close) or 'minute': scheduled entries fill at "
                          'entry_time and date-scheduled exits at exit_time on lake.option_bars_1m (1-minute trades; '
                          'contracts are still picked on the daily close); no minute bar -> the close, counted',
                          choices=_ch(('daily', 'Daily close', 'Every fill at the session close.'),
                                      ('minute', 'Minute bars', 'Entries at entry_time, scheduled exits at exit_time '
                                                                '(first 1-minute trade in the window); minute data '
                                                                'from 2024-01-18, loading newest month first.')),
                          full=True),
    'entry_time': _f('Entry time (ET)', 'entry time', 'text', 'HH:MM, 09:30-16:14',
                     'minute mode: scheduled entries fill at the first 1-minute bar at or after this ET time',
                     when={'field': 'fill_resolution', 'eq': 'minute'}),
    'exit_time': _f('Exit time (ET)', 'exit time', 'text', 'HH:MM; time, DTE and max-hold exits',
                    'minute mode: date-scheduled exits (sessions before expiry, DTE, max hold) fill at the first '
                    '1-minute bar at or after this ET time',
                    when={'field': 'fill_resolution', 'eq': 'minute'}),
    'minute_window': _f('Wait for a trade', 'minute window', 'number', 'Minutes after the time, else the close',
                        'minute mode: minutes after entry_time / exit_time to wait for a trade before falling back to '
                        'the daily close', min=1, max=390, step=1, int=True, suffix=' min',
                        when={'field': 'fill_resolution', 'eq': 'minute'}),
    'minute_price': _f('Minute price', 'minute px', 'segmented', 'Which price of the minute bar fills',
                       "minute mode: 'close' (last trade of the minute), 'vwap' or 'mid_hl' ((high + low) / 2)",
                       choices=_ch(('close', 'Close'), ('vwap', 'VWAP'), ('mid_hl', 'Mid high/low')),
                       when={'field': 'fill_resolution', 'eq': 'minute'}, full=True),
    'intraday_triggers': _f('Minute TP / SL', 'minute triggers', 'toggle', 'Check take profit / stops on every minute bar',
                            'minute mode: take profit, stop loss and trailing stop are checked on each 1-minute bar '
                            'and fill at the first bar that crosses (stops: the worse of the bar open and the level; '
                            'take profit: the limit); a day without minute bars is checked the daily way',
                            when={'field': 'fill_resolution', 'eq': 'minute'}),
}

# ------------------------------------------------------------------------------------------- options layout

GROUPS: list[dict] = [
    {'id': 'strategy', 'title': 'Strategy', 'short': 'Strategy', 'sections': [
        {'id': 'structure', 'title': '', 'items': ['structure']},
    ]},
    {'id': 'strikes', 'title': 'Strikes & expiry', 'short': 'Strikes', 'sections': [
        {'id': 'strikes', 'title': 'Strikes', 'items': ['put_delta', 'call_delta', 'wing_mode', 'wing_width', 'wing_delta']},
        {'id': 'collar', 'title': 'Collar put', 'when': {'structure': ['Collar']},
         'items': ['collar_put_mode', 'collar_put_exercise']},
        {'id': 'ratio', 'title': 'Ratio', 'when': {'structure': ['Put ratio spread', 'Call ratio spread']},
         'items': ['ratio_shorts']},
        {'id': 'box', 'title': 'Box pricing', 'when': {'structure': BOXES},
         'note': 'Choosing a box sets costs to $0.65 per contract per leg, no fee and no slippage (Costs step); you can '
                 'change them.',
         'items': ['box_pricing', 'box_rate_spread_bps']},
        {'id': 'calendar', 'title': 'Calendar', 'when': {'structure': ['Calendar spread']},
         'items': ['calendar_kind', 'calendar_strike', 'far_dte']},
        {'id': 'expiry', 'title': 'Expiry', 'items': ['dte_min', 'dte_max', 'target_dte', 'monthly_only']},
        {'id': 'entry', 'title': 'Entry schedule', 'items': ['entry_freq', 'every_n']},
        {'id': 'range', 'title': 'Backtest range', 'when': OPTIONS_ONLY, 'items': ['start', 'end']},
        {'id': 'selection', 'title': 'Contract selection', 'advanced': True, 'items': ['min_volume', 'max_delta_miss']},
    ]},
    {'id': 'exits', 'title': 'Exits', 'short': 'Exits', 'sections': [
        {'id': 'pnl', 'title': 'Profit & loss', 'items': ['take_profit_pct', 'stop_loss_pct', 'trailing_stop_pct', 'trigger']},
        {'id': 'time', 'title': 'Time', 'items': ['exit_sessions_before_expiry', 'exit_at_dte', 'max_hold_days']},
        {'id': 'breach', 'title': 'Strike breach', 'when': {'legs': 'short'}, 'items': ['exit_on_breach']},
        {'id': 'roll', 'title': 'Rolling', 'when': [{'legs': 'short'}, NOT_BOX],
         'items': ['roll_on', 'roll_delta', 'roll_dte', 'roll_out_dte', 'roll_for_credit', 'roll_fallback', 'max_rolls',
                   'roll_qty']},
        {'id': 'marks', 'title': 'Marks', 'advanced': True, 'items': ['mark_missing']},
    ]},
    {'id': 'size', 'title': 'Size & margin', 'short': 'Size', 'sections': [
        {'id': 'overlay_note', 'title': '', 'when': {'scope': 'overlay'}, 'items': ['@overlay_size_note']},
        {'id': 'account', 'title': 'Account', 'when': OPTIONS_ONLY, 'items': ['capital', 'margin_model', 'pm_move']},
        {'id': 'covered', 'title': 'Covered call size', 'when': COVERED,
         'note': 'On each holding chosen in the overlay step: one call per 100 shares held and not already covered, at '
                 'that holding’s own strike. No margin beyond the shares. A holding under 100 shares, or with every '
                 'round lot covered, is skipped (logged per holding).',
         'items': ['cc_round_lots', '@covered_fixed_warning']},
        {'id': 'position', 'title': 'Position size', 'items': ['sizing', 'bp_pct', 'fixed_qty', 'risk_pct', 'max_contracts']},
        {'id': 'called_away', 'title': 'Shares called away', 'when': COVERED,
         'note': 'Hold to expiry (Exits: 0 sessions before) for shares to be called away.',
         'items': ['called_away', 'cc_reenter_after_rebuy']},
        {'id': 'basis', 'title': 'Cost-basis guard', 'when': COVERED,
         'items': ['min_strike_vs_basis', 'basis_mode', 'below_basis']},
        {'id': 'premium', 'title': 'Premium collected', 'items': ['premium']},
    ]},
    {'id': 'guard', 'title': 'Guard rails', 'short': 'Guards', 'sections': [
        {'id': 'exposure', 'title': 'Exposure',
         'items': ['max_bp_util', 'max_open', 'max_name_exposure', 'max_sector_exposure', 'dd_pause_pct']},
        {'id': 'entry', 'title': 'Entry filters', 'items': ['min_credit', 'iv_min', 'iv_max', 'trend_sma', 'avoid_earnings']},
        {'id': 'regime', 'title': 'Market regime',
         'note': 'Checked at each entry with that session’s close only (no look-ahead). Skips show up in Data & guard rails.',
         'items': ['vix_min', 'vix_max', 'require_contango', 'vix_pct_max', 'iv_rank_min', 'iv_rank_max', 'iv_rv_min', 'avoid_events',
                   'event_window']},
        {'id': 'risk', 'title': 'Margin calls & risk',
         'items': ['margin_call', 'portfolio_dd_stop', 'dd_stop_scope', 'dd_resume']},
        {'id': 'margin_policy', 'title': 'Margin call policy', 'advanced': True,
         'items': ['maint_rate', 'margin_buffer', 'liquidation_order', 'liquidate_to', 'margin_warn_pct']},
    ]},
    {'id': 'costs', 'title': 'Costs', 'short': 'Costs', 'sections': [
        {'id': 'fills', 'title': 'Fees & slippage', 'items': ['fee_pct', 'commission', 'slippage_pct']},
        {'id': 'liquidity', 'title': 'Liquidity', 'items': ['max_volume_pct', 'impact_coef']},
        {'id': 'fill_timing', 'title': 'Fill timing', 'items': ['fill_resolution', 'entry_time', 'exit_time',
                                                                'minute_window', 'minute_price', 'intraday_triggers']},
        {'id': 'assignment', 'title': 'Assignment & cash',
         'items': ['early_assignment', 'early_assign_dte', 'early_assign_itm', 'interest_on_cash']},
        {'id': 'pricing', 'title': 'Pricing & splits', 'advanced': True,
         'items': ['rate_match', 'pricing_model', 'split_handling']},
    ]},
    # not a builder step: the portfolio overlay step and the top bar render these
    {'id': 'elsewhere', 'title': 'Edited elsewhere', 'short': '', 'builder': False, 'sections': [
        {'id': 'header', 'title': 'Top bar / overlay underlying', 'items': ['ticker']},
        {'id': 'overlay_scope', 'title': 'Portfolio overlay scope',
         'items': ['cc_underlyings', 'put_underlyings', 'put_assigned', 'put_buy_holdings', 'bp_split']},
    ]},
]

# Config fields deliberately without a UI, with the reason. Empty today: every field has a widget.
_JSON_ONLY = 'a JSON object set in config files or the Config JSON dialog (docs/CLI.md); not in the builder yet'
HIDDEN: dict[str, str] = {
    'vix_steps': _JSON_ONLY, 'vix_tranche': _JSON_ONLY + ' (goes with vix_steps)', 'after_loss': _JSON_ONLY,
    'roll': _JSON_ONLY, 'pm_grid': _JSON_ONLY,
    'quotes': 'SPX quote-based fills (OptionsDX 2010-2023); set in config files or the Config JSON dialog (docs/CLI.md)',
    'quote_series': 'goes with quotes (both | pm | am); set in config files or the Config JSON dialog',
    'bp_base': 'portfolio overlay bp_pct base (excess | equity); set in config files or the Config JSON dialog '
               '(docs/CLI.md)',
}

# ------------------------------------------------------------------------------------------- portfolio fields

PORTFOLIO_FIELDS: dict[str, dict] = {
    'holdings': _f('Holdings', 'holdings', 'custom', override='holdings',
                   help='list of {symbol, weight}; weights are fractions of equity summing to <= 1 (the rest is cash)'),
    'start': _f('From', 'start', 'custom', override='pf_date_range', help='start YYYY-MM-DD (prices from 2016-01-04)'),
    'end': _f('To', 'end', 'part', part_of='start', help='end YYYY-MM-DD'),
    'capital': _f('Starting capital', 'capital', 'number', help='starting account in $', min=1000, max=10_000_000,
                  step=10_000, prefix='$', int=True, hardMax=1e10, width='w-36'),
    'benchmark': _f('Benchmark', 'benchmark', 'custom', 'Total return, from the same capital',
                    'total-return benchmark symbol', override='benchmark'),
    'rebalance': _f('Rebalance', 'rebalance', 'segmented', help='when stock weights are reset to target',
                    choices=_ch(('none', 'None', 'Buy once and let the weights drift.'),
                                ('monthly', 'Month', 'Back to target on the first session of each month.'),
                                ('quarterly', 'Quarter', 'Back to target on the first session of each quarter.'),
                                ('yearly', 'Year', 'Back to target on the first session of each year.'),
                                ('drift', 'Drift', 'Back to target when any weight is more than the drift band off.')),
                    full=True, size='sm'),
    'drift_pct': _f('Drift band', 'drift', 'slider', 'Percentage points off target',
                    'percentage points off target that trigger a drift rebalance',
                    min=1, max=25, step=0.5, unit='pts', hardMin=0.1, hardMax=100, when={'field': 'rebalance', 'eq': 'drift'}),
    'leverage': _f('Stock exposure', 'leverage', 'slider', '× equity, reset at each rebalance',
                   'stock exposure = leverage x weight x equity (1.0 = none; reg_t allows up to 2)',
                   min=1, max=2, step=0.05, unit='×', hardMax=4),
    'cost_bps': _f('Stock trade cost', 'stock cost', 'number', 'Per trade, on traded value (commission + spread)',
                   'trading cost per stock trade in basis points', min=0, max=50, step=0.5, unit='bps', hardMax=500,
                   width='w-28'),
    'margin_model': _f('Margin model', 'margin model', 'segmented', help='account rules shared with the overlay',
                       choices=_ch(('reg_t', 'Reg-T', 'Stock needs 50% of its value to open (initial) and 25% to hold '
                                                      '(maintenance). Short options use the Reg-T naked formula.'),
                                   ('pm', 'Portfolio stress', 'Stock needs the stress move × its value. Options need '
                                                              'their worst loss over ± that move.'),
                                   ('cash', 'Cash', 'No margin loan and no naked options: leverage stays at 1.0× and '
                                                    'short puts are cash-secured.')),
                       full=True),
    'pm_move': _f('Stress move ±', 'stress', 'slider', 'Requirement = this move × value', 'portfolio-margin stress move',
                  min=0.03, max=0.5, step=0.01, scale=100, suffix='%', hardMin=0.01, hardMax=0.9,
                  when={'field': 'margin_model', 'eq': 'pm'}),
    'interest_on_cash': _f('Interest on cash', 'cash interest', 'toggle', 'Positive cash earns the 1-month T-bill rate',
                           'positive cash earns the 1M T-bill rate'),
    'margin_spread': _f('Margin loan spread', 'spread', 'slider', 'A negative cash balance pays T-bill + this, daily /252',
                        'a margin loan pays T-bill + this spread',
                        min=0, max=0.05, step=0.0025, scale=100, suffix='%', hardMax=0.2),
    'dividends': _f('Dividends', 'dividends', 'segmented',
                    help="'reinvest' (DRIP, default), 'cash' (paid to cash; the next rebalance invests it) or "
                         "'money_market' (swept to the money market, earns the T-bill, never reinvested)",
                    choices=_ch(('reinvest', 'Reinvest', 'DRIP: each dividend buys more of the same holding at the '
                                                         'ex-date close.'),
                                ('cash', 'Cash', 'Paid into cash on the ex-date. The next rebalance invests it; until '
                                                 'then it earns cash interest if that is on.'),
                                ('money_market', 'Money market', 'Swept to a money market earning the 1-month T-bill and '
                                                                 'never reinvested. With an overlay set to Pool, it can '
                                                                 'fund extra contracts.')),
                    full=True),
    'margin_call': _f('On a margin call', 'margin call', 'segmented', 'When equity falls below the maintenance requirement',
                      'liquidate or flag on a margin call',
                      choices=_ch(('liquidate', 'Liquidate', 'Close options first (largest requirement first), then '
                                                             'sell stock pro rata until the maintenance requirement is '
                                                             'met.'),
                                  ('flag', 'Flag only', 'Log the call and keep every position: shows how deep the hole '
                                                        'got.')),
                      full=True),
}

PF_GROUPS: list[dict] = [
    {'id': 'holdings', 'title': 'Holdings', 'short': 'Holdings', 'sections': [
        {'id': 'holdings', 'title': '', 'items': ['holdings']}]},
    {'id': 'rebalance', 'title': 'Rebalance & leverage', 'short': 'Rebalance', 'sections': [
        {'id': 'rebalance', 'title': 'Rebalance', 'items': ['rebalance', 'drift_pct']},
        {'id': 'leverage', 'title': 'Leverage', 'items': ['leverage', '@leverage_note']},
        {'id': 'range', 'title': 'Backtest range', 'items': ['start', 'end']},
        {'id': 'account', 'title': 'Account', 'items': ['capital', 'benchmark']}]},
    {'id': 'margin', 'title': 'Margin & financing', 'short': 'Margin', 'sections': [
        {'id': 'margin', 'title': 'Margin model', 'items': ['margin_model', 'pm_move']},
        {'id': 'financing', 'title': 'Financing', 'items': ['interest_on_cash', 'margin_spread']},
        {'id': 'dividends', 'title': 'Dividends', 'items': ['dividends']},
        {'id': 'margin_call', 'title': 'Margin call', 'items': ['margin_call']}]},
    {'id': 'overlay', 'title': 'Options overlay', 'short': 'Overlay', 'sections': [
        {'id': 'overlay', 'title': '', 'items': ['@overlay']}]},
    {'id': 'costs', 'title': 'Costs', 'short': 'Costs', 'sections': [
        {'id': 'costs', 'title': '', 'items': ['cost_bps', '@pf_costs_note']}]},
]

PF_HIDDEN: dict[str, str] = {
    'universe': 'a point-in-time universe object (optlab/universe.py); set in JSON configs or the Config JSON dialog',
}

# ------------------------------------------------------------------------------------------- guard and payload

_ENGINE_CHOICES = {
    'wing_mode': ['width', 'delta'], 'trigger': ['close', 'intraday'], 'mark_missing': ['last', 'model'],
    'sizing': ['bp_pct', 'fixed', 'risk_pct'], 'margin_model': ['reg_t', 'cash', 'pm'], 'margin_call': ['liquidate', 'flag'],
    'entry_freq': engine.ENTRY_FREQS, 'premium': engine.PREMIUM_MODES, 'rate_match': engine.RATE_MATCH,
    'basis_mode': engine.BASIS_MODES, 'below_basis': engine.BELOW_BASIS, 'called_away': engine.CALLED_AWAY,
    'put_assigned': engine.PUT_ASSIGNED, 'bp_split': engine.BP_SPLITS, 'early_assignment': engine.EARLY_ASSIGNMENT,
    'liquidation_order': engine.LIQUIDATION_ORDERS, 'dd_stop_scope': engine.DD_STOP_SCOPES,
    'split_handling': engine.SPLIT_HANDLING, 'pricing_model': engine.PRICING_MODELS, 'roll_on': engine.ROLL_ON,
    'roll_fallback': engine.ROLL_FALLBACK, 'roll_qty': engine.ROLL_QTY, 'collar_put_mode': ext.COLLAR_PUT_MODES,
    'collar_put_exercise': ext.COLLAR_PUT_EXERCISE, 'calendar_kind': ext.CALENDAR_KINDS,
    'calendar_strike': ext.CALENDAR_STRIKES, 'fill_resolution': intraday.FILL_RESOLUTIONS,
    'minute_price': intraday.MINUTE_PRICES, 'box_pricing': ext.BOX_PRICINGS,
}
_PF_ENGINE_CHOICES = {'rebalance': portfolio.REBALANCES, 'margin_call': portfolio.MARGIN_CALLS,
                      'dividends': portfolio.DIVIDENDS}
WIDGETS = {'slider', 'number', 'select', 'segmented', 'toggle', 'nullable', 'text', 'list', 'custom', 'part'}


def _check_one(kind: str, cls, meta: dict, hidden: dict, groups: list[dict], engine_choices: dict) -> list[str]:
    errs = []
    names = [f.name for f in fields(cls)]
    for n in names:
        if n not in meta and n not in hidden:
            errs.append(f'{kind}.{n} has no field metadata and no hidden entry (optlab/fieldmeta.py)')
    for n in list(meta) + list(hidden):
        if n not in names:
            errs.append(f'{kind}.{n} is in fieldmeta but not a {cls.__name__} field')
    placed: dict[str, int] = {}
    for g in groups:
        for s in g['sections']:
            for it in s['items']:
                if not it.startswith('@'):
                    placed[it] = placed.get(it, 0) + 1
    for n in meta:
        if placed.get(n, 0) != 1:
            errs.append(f'{kind}.{n} must be in exactly one section (found {placed.get(n, 0)})')
        w = meta[n]['widget']
        if w not in WIDGETS:
            errs.append(f'{kind}.{n}: unknown widget {w!r}')
        if w == 'part' and meta[n].get('part_of') not in meta:
            errs.append(f'{kind}.{n}: part_of must name another field')
        if w in ('slider', 'number', 'nullable') and not {'min', 'max', 'step'} <= meta[n].keys():
            errs.append(f'{kind}.{n}: {w} needs min, max and step')
        if w in ('select', 'segmented') and not meta[n].get('choices'):
            errs.append(f'{kind}.{n}: {w} needs choices')
    for n in placed:
        if n not in meta:
            errs.append(f'{kind}: section item {n!r} has no field metadata')
    for n, allowed in engine_choices.items():
        ch = meta.get(n, {}).get('choices')
        if ch is not None:
            got = [c['value'] for c in ch if c['value'] is not None]
            if got != list(allowed):
                errs.append(f'{kind}.{n}: choices {got} != engine {list(allowed)}')
    return errs


def problems() -> list[str]:
    return (_check_one('Config', Config, OPTION_FIELDS, HIDDEN, GROUPS, _ENGINE_CHOICES)
            + _check_one('PortfolioConfig', PortfolioConfig, PORTFOLIO_FIELDS, PF_HIDDEN, PF_GROUPS, _PF_ENGINE_CHOICES))


def check() -> None:
    """Raise if an engine field misses the UI metadata (a new Config field must be placed or hidden on purpose)."""
    p = problems()
    if p:
        raise AssertionError('field metadata out of date:\n  ' + '\n  '.join(p))


def _with_place(meta: dict, groups: list[dict]) -> dict:
    out = {k: dict(v) for k, v in meta.items()}
    for g in groups:
        for s in g['sections']:
            for it in s['items']:
                if it in out:
                    out[it]['group'], out[it]['section'] = g['id'], s['id']
    return out


def payload() -> dict:
    """The /api/meta `fields` block: options and portfolio fields with their group/section, layout and hidden lists."""
    return {'options': _with_place(OPTION_FIELDS, GROUPS), 'portfolio': _with_place(PORTFOLIO_FIELDS, PF_GROUPS),
            'groups': GROUPS, 'pf_groups': PF_GROUPS, 'hidden': HIDDEN, 'pf_hidden': PF_HIDDEN}


def option_help() -> dict[str, str]:
    return {k: v.get('help', '') for k, v in OPTION_FIELDS.items()}


def portfolio_help() -> dict[str, str]:
    return {k: v.get('help', '') for k, v in PORTFOLIO_FIELDS.items()}
