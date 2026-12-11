import type { PlanRequest } from './api'
import type { Answers, OptPreview, StrategyKey } from './types'

/** The builder's three answers, and how they become a real engine config (webapp/API.md: Config, PortfolioConfig). */

export interface StrategyInfo {
  key: StrategyKey
  start: 'shares' | 'cash'
  structure: string
  label: string
  what: string
  risk: string
}

export const STRATEGIES: StrategyInfo[] = [
  {
    key: 'put_overlay', start: 'shares', structure: 'Short put', label: 'Sell a monthly put on top',
    what: 'Keep the shares and sell one put a month against your spare buying power for extra premium.',
    risk: 'Adds downside: in a sharp fall the shares and the put lose together.',
  },
  {
    key: 'covered_call', start: 'shares', structure: 'Covered call', label: 'Sell covered calls',
    what: 'Sell a call against every 100 shares and keep the premium.',
    risk: 'Caps your upside: in a strong rally the shares are called away at the strike.',
  },
  {
    key: 'collar', start: 'shares', structure: 'Collar', label: 'Protect them with a collar',
    what: 'Buy a put below the price for protection, paid for by selling a call above it.',
    risk: 'Gives up gains above the call strike; the protection only starts below the put strike.',
  },
  {
    key: 'cash_put', start: 'cash', structure: 'Short put', label: 'Sell cash-secured puts',
    what: 'Get paid each month for agreeing to buy below today’s price, with the full purchase price set aside in cash.',
    risk: 'You keep only the premium when prices rise, and take most of the loss when they fall.',
  },
  {
    key: 'margin_put', start: 'cash', structure: 'Short put', label: 'Sell puts on margin',
    what: 'Sell a put about 45 days out each month in a margin account, using part of your buying power, and buy it back at 65% of its maximum profit.',
    risk: 'More contracts per dollar: a sharp fall can trigger a margin call that closes the put at its worst price.',
  },
  {
    key: 'strangle', start: 'cash', structure: 'Short strangle', label: 'Sell a strangle',
    what: 'Sell a put below and a call above the price; keep both premiums if it stays in between.',
    risk: 'The call side has no cap: a big move either way can cost many months of premium.',
  },
  {
    key: 'put_spread', start: 'cash', structure: 'Put credit spread', label: 'Sell a put credit spread',
    what: 'Sell a put and buy a cheaper one below it, so the worst case is known up front.',
    risk: 'Smaller premium; a fall through both strikes loses the full width each time.',
  },
]

export const RISKS = [
  { key: 'cautious', label: 'Cautious', delta: 0.16, bp: 0.2, text: 'Strikes further away (16 delta), 20% of spare buying power.' },
  { key: 'balanced', label: 'Balanced', delta: 0.3, bp: 0.3, text: 'Strikes nearer the price (30 delta), 30% of spare buying power.' },
  { key: 'bold', label: 'Bold', delta: 0.4, bp: 0.45, text: 'Strikes close to the price (40 delta), 45% of spare buying power.' },
] as const

export const WINDOWS = [
  { key: 'all', label: 'All option history' },
  { key: '2y', label: 'Last 2 years' },
  { key: '1y', label: 'Last 12 months' },
] as const
export type WindowKey = (typeof WINDOWS)[number]['key']

export function strategy(k: StrategyKey): StrategyInfo {
  return STRATEGIES.find((s) => s.key === k) ?? STRATEGIES[0]
}

export function windowRange(w: WindowKey, optionsStart: string, last: string): { start: string; end: string } {
  if (w === 'all') return { start: optionsStart, end: last }
  const d = new Date(last + 'T00:00:00Z')
  d.setUTCFullYear(d.getUTCFullYear() - (w === '2y' ? 2 : 1))
  const s = d.toISOString().slice(0, 10)
  return { start: s < optionsStart ? optionsStart : s, end: last }
}

export function planLabel(a: Answers): string {
  const s = strategy(a.strategy)
  const risk = RISKS.find((r) => r.key === a.risk)?.label.toLowerCase() ?? a.risk
  return a.start === 'shares' ? `${a.ticker} shares: ${s.label.toLowerCase()} (${risk})` : `${a.ticker} from cash: ${s.label.toLowerCase()} (${risk})`
}

export function buildRequest(a: Answers, start: string, end: string): PlanRequest {
  const s = strategy(a.strategy)
  const r = RISKS.find((x) => x.key === a.risk) ?? RISKS[1]
  const capital = a.capital ?? 100000
  const opt: Record<string, unknown> = {
    ticker: a.ticker,
    structure: s.structure,
    start,
    end,
    capital,
    entry_freq: 'monthly',
    target_dte: 45,
    dte_min: 20,
    dte_max: 60,
    take_profit_pct: 50,
    sizing: 'bp_pct',
    bp_pct: r.bp,
    put_delta: r.delta,
    call_delta: r.delta,
  }
  // Cash-secured: a cash account, every put backed by its full strike value. On margin: Reg-T, sized by the risk level.
  if (a.strategy === 'cash_put') Object.assign(opt, { margin_model: 'cash', bp_pct: 1.0 })
  // Any listed expiry nearest 45 days (weeklies too), bought back at 65% of the credit.
  if (a.strategy === 'margin_put') Object.assign(opt, { margin_model: 'reg_t', monthly_only: false, take_profit_pct: 65 })
  if (a.strategy === 'put_spread') Object.assign(opt, { wing_mode: 'delta', wing_delta: Math.max(0.05, r.delta / 2) })
  if (a.strategy === 'covered_call') Object.assign(opt, { cc_underlyings: 'all' })
  if (a.strategy === 'collar') Object.assign(opt, { put_delta: Math.max(0.1, r.delta - 0.05) })
  if (s.start === 'cash') return { mode: 'options', config: opt }
  return {
    mode: 'portfolio',
    portfolio: { holdings: [{ symbol: a.ticker, weight: 1 }], start, end, capital, rebalance: 'quarterly' },
    options: opt,
  }
}

/** The "this plan loses money if…" checks for /api/next/premortem, from today's preview. */
export interface PremortemCheck {
  id: string
  side: 'down' | 'up'
  move: number
  price: number
  text: string
}

export function premortemChecks(k: StrategyKey, p: OptPreview, ticker: string): PremortemCheck[] {
  if (!p.ok || !p.spot || !p.legs) return []
  const spot = p.spot
  const out: PremortemCheck[] = []
  const shortPut = p.legs.find((l) => l.kind === 'P' && l.side < 0)
  const shortCall = p.legs.find((l) => l.kind === 'C' && l.side < 0)
  const longPut = p.legs.find((l) => l.kind === 'P' && l.side > 0)
  const bes = [...(p.breakevens ?? [])].sort((x, y) => x - y)
  const below = bes.filter((b) => b < spot)
  const above = bes.filter((b) => b > spot)
  if (k === 'covered_call' || k === 'collar') {
    if (shortCall)
      out.push({ id: 'cap', side: 'up', move: shortCall.strike / spot - 1, price: shortCall.strike,
        text: `${ticker} rises above the $${shortCall.strike} call strike: gains past it go to the call buyer` })
    if (k === 'collar' && longPut)
      out.push({ id: 'floor', side: 'down', move: longPut.strike / spot - 1, price: longPut.strike,
        text: `${ticker} falls below the $${longPut.strike} put strike: the protection starts there` })
    else if (below.length)
      out.push({ id: 'be_down', side: 'down', move: below[below.length - 1] / spot - 1, price: below[below.length - 1],
        text: `${ticker} falls below $${below[below.length - 1].toFixed(2)}: the premium no longer covers the shares’ fall` })
    return out
  }
  if (below.length)
    out.push({ id: 'be_down', side: 'down', move: below[below.length - 1] / spot - 1, price: below[below.length - 1],
      text: `${ticker} closes below $${below[below.length - 1].toFixed(2)} at expiration` })
  if (above.length)
    out.push({ id: 'be_up', side: 'up', move: above[0] / spot - 1, price: above[0],
      text: `${ticker} closes above $${above[0].toFixed(2)} at expiration` })
  if (shortPut)
    out.push({ id: 'strike', side: 'down', move: shortPut.strike / spot - 1, price: shortPut.strike,
      text: `${ticker} finishes below the $${shortPut.strike} put strike (assignment or a cash settlement)` })
  return out
}
