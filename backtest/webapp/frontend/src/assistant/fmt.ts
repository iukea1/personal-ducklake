import { ENTRY_LABEL, fieldLabel, fmtField, MARGIN_LABEL, SIZING_LABEL } from '../lib/fields'
import { money, monthYear, num, pct, shortDate, spct } from '../lib/format'
import { fmtPf, holdingsString, PF_FIELDS, PF_LABEL, REBALANCE_LABEL } from '../lib/portfolio'
import type { ConfigKey, Holding, PfKey } from '../types'
import type { RankRow, Usage } from './types'

const PF_KEYS = new Set<string>([
  'holdings', 'rebalance', 'drift_pct', 'leverage', 'cost_bps', 'margin_spread', 'benchmark',
])

/** "options.put_delta" -> ["options", "put_delta"]; a bare field keeps scope null. */
export function splitField(f: string): [string | null, string] {
  const i = f.indexOf('.')
  return i < 0 ? [null, f] : [f.slice(0, i), f.slice(i + 1)]
}

function isPfField(f: string): boolean {
  const [scope, k] = splitField(f)
  return scope === 'portfolio' || (scope === null && PF_KEYS.has(k))
}

const EXTRA_LABEL: Record<string, string> = {
  ticker: 'ticker',
  structure: 'strategy',
  overlay: 'overlay',
  options: 'overlay',
  overlay_on: 'overlay',
  sizing: 'sizing',
  dates: 'date range',
  range: 'date range',
}

/** A short human label for a field name the assistant uses. In a portfolio, "options.*" is the overlay's. */
export function fieldName(f: string, portfolio = false): string {
  const [scope, k] = splitField(f)
  const base = EXTRA_LABEL[k] ?? (isPfField(f) ? (PF_LABEL[k as PfKey] ?? k.replace(/_/g, ' ')) : fieldLabel(k))
  return portfolio && (scope === 'options' || scope === 'overlay') && base !== 'overlay' ? `overlay ${base}` : base
}

function isHoldings(v: unknown): v is Holding[] {
  return Array.isArray(v) && v.every((h) => h && typeof h === 'object' && 'symbol' in h)
}

/** A field's value for display: the same units the builder shows. */
export function fieldValue(f: string, v: unknown): string {
  const [, k] = splitField(f)
  if (v === null || v === undefined) return 'off'
  if (typeof v === 'boolean') return v ? 'on' : 'off'
  if (isHoldings(v)) return holdingsString({ holdings: v }, 4)
  if (typeof v === 'number') {
    if (isPfField(f) && PF_FIELDS[k as PfKey]) return fmtPf(k as PfKey, v)
    if (k === 'take_profit_pct' || k === 'stop_loss_pct' || k === 'dd_pause_pct') return `${num(v, 0)}%`
    return fmtField(k as ConfigKey, v)
  }
  if (typeof v === 'string') {
    if (k === 'start' || k === 'end') return monthYear(v)
    if (k === 'margin_model') return MARGIN_LABEL[v] ?? v
    if (k === 'entry_freq') return ENTRY_LABEL[v] ?? v
    if (k === 'sizing') return SIZING_LABEL[v] ?? v
    if (k === 'rebalance') return REBALANCE_LABEL[v] ?? v
    return v
  }
  if (typeof v === 'object') {
    const o = v as Record<string, unknown>
    if ('start' in o && 'end' in o) return `${monthYear(String(o.start))} → ${monthYear(String(o.end))}`
    return Object.entries(o)
      .map(([kk, vv]) => fieldValue(kk, vv))
      .join(' · ')
  }
  return String(v)
}

/** {"options.put_delta": 0.25} -> "put Δ 0.25": a short chip text. */
export function changeText(f: string, v: unknown, portfolio = false): string {
  return `${fieldName(f, portfolio)} ${fieldValue(f, v)}`
}

export const sameValue = (a: unknown, b: unknown) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null)

/* ---------------------------------------------------------------------------------------- tokens */

export function ktok(n: number | null | undefined): string {
  if (!n || !Number.isFinite(n)) return '0'
  if (n >= 1e6) return `${(n / 1e6).toFixed(1).replace(/\.0$/, '')}M`
  if (n >= 1e3) return `${(n / 1e3).toFixed(n >= 1e4 ? 0 : 1).replace(/\.0$/, '')}k`
  return String(Math.round(n))
}

export function usd(x: number | null | undefined): string {
  if (x === null || x === undefined || !Number.isFinite(x)) return '$0'
  if (x === 0) return '$0'
  if (x < 0.01) return `$${x.toFixed(4)}`
  return `$${x.toFixed(2)}`
}

export function usageLine(u: Usage | null | undefined): string {
  if (!u) return ''
  const parts = [`${ktok(u.input_tokens)} in / ${ktok(u.output_tokens)} out tokens`]
  if (u.est_cost_usd !== undefined) parts.push(usd(u.est_cost_usd))
  return parts.join(' · ')
}

/* ---------------------------------------------------------------------------------------- ranking */

/** First numeric value among the candidate column names. */
export function pickNum(row: RankRow | Record<string, unknown> | null | undefined, keys: string[]): number | null {
  if (!row) return null
  for (const k of keys) {
    const v = row[k]
    if (typeof v === 'number' && Number.isFinite(v)) return v
  }
  return null
}

export function pickStr(row: RankRow | null | undefined, keys: string[]): string | null {
  if (!row) return null
  for (const k of keys) {
    const v = row[k]
    if (typeof v === 'string' && v) return v
  }
  return null
}

export function pickBool(row: RankRow | null | undefined, keys: string[]): boolean | null {
  if (!row) return null
  for (const k of keys) {
    const v = row[k]
    if (typeof v === 'boolean') return v
    if (v === 0 || v === 1) return v === 1
  }
  return null
}

export const COL = {
  cagr: ['cagr'],
  bench: ['bench_cagr', 'spy_cagr', 'benchmark_cagr'],
  excess: ['excess_cagr', 'excess', 'cagr_vs_spy', 'cagr_excess'],
  dd: ['max_drawdown', 'max_dd'],
  sharpe: ['sharpe'],
  total: ['total_return'],
  h1: ['beats_h1', 'h1_beats', 'beats_first_half', 'first_half_beats', 'h1_beats_spy'],
  h2: ['beats_h2', 'h2_beats', 'beats_second_half', 'second_half_beats', 'h2_beats_spy'],
  h1x: ['h1_excess', 'first_half_excess', 'h1_excess_cagr'],
  h2x: ['h2_excess', 'second_half_excess', 'h2_excess_cagr'],
}

/* ---------------------------------------------------------------------------------------- diagnostics */

type Chip = { k: string; text: string; tone: '' | 'neg' | 'pos' }

const n = (d: Record<string, unknown>, k: string) => (typeof d[k] === 'number' && Number.isFinite(d[k]) ? (d[k] as number) : null)
const sgn = (x: number | null) => (x === null ? '' : x < 0 ? 'neg' : x > 0 ? 'pos' : '') as Chip['tone']

/** The baseline's weak spots as short chips, from the server's `diagnostics` row. Unknown keys are shown plainly. */
export function diagChips(d: Record<string, unknown> | null | undefined): Chip[] {
  if (!d) return []
  const out: Chip[] = []
  const used = new Set(['run_id', 'id', 'cagr', 'spy_cagr', 'sharpe'])
  const add = (keys: string[], text: string | null, tone: Chip['tone'] = '') => {
    keys.forEach((k) => used.add(k))
    if (text) out.push({ k: keys[0], text, tone })
  }
  const ex = n(d, 'excess_cagr')
  add(['excess_cagr'], ex === null ? null : `CAGR ${spct(ex, 1)} vs SPY`, sgn(ex))
  const dd = n(d, 'max_dd') ?? n(d, 'max_drawdown')
  const sdd = n(d, 'spy_max_dd')
  add(['max_dd', 'max_drawdown', 'spy_max_dd'], dd === null ? null : `max DD ${pct(dd, 1)}${sdd !== null ? ` (SPY ${pct(sdd, 1)})` : ''}`, dd !== null && sdd !== null && dd < sdd ? 'neg' : '')
  const h1 = n(d, 'h1_excess')
  const h2 = n(d, 'h2_excess')
  add(['h1_excess'], h1 === null ? null : `1st half ${spct(h1, 1)} vs SPY`, sgn(h1))
  add(['h2_excess'], h2 === null ? null : `2nd half ${spct(h2, 1)} vs SPY`, sgn(h2))
  const wy = d.worst_year
  const wyx = n(d, 'worst_year_excess')
  add(['worst_year', 'worst_year_excess'], wy === null || wy === undefined ? null : `worst year ${wy}${wyx !== null ? ` (${spct(wyx, 1)} vs SPY)` : ''}`, sgn(wyx))
  const wt = n(d, 'worst_trade')
  const wtd = typeof d.worst_trade_date === 'string' ? d.worst_trade_date : null
  const wtm = n(d, 'worst_trade_spot_move')
  add(
    ['worst_trade', 'worst_trade_date', 'worst_trade_spot_move'],
    wt === null ? null : `worst trade ${money(wt)}${wtd ? ` on ${shortDate(wtd)}` : ''}${wtm !== null ? ` (stock ${spct(wtm, 1)})` : ''}`,
    'neg',
  )
  const w3 = n(d, 'worst3_pnl')
  add(['worst3_pnl'], w3 === null ? null : `worst 3 trades ${money(w3)}`, 'neg')
  const we = d.worst_exit
  const wep = n(d, 'worst_exit_pnl')
  add(['worst_exit', 'worst_exit_pnl'], we ? `worst exit: ${String(we)}${wep !== null ? ` ${money(wep)}` : ''}` : null, wep !== null && wep < 0 ? 'neg' : '')
  const uw = n(d, 'longest_underwater_days')
  add(['longest_underwater_days'], uw === null ? null : `${uw} days underwater`, uw !== null && uw > 180 ? 'neg' : '')
  const wr = n(d, 'win_rate')
  add(['win_rate'], wr === null ? null : `win rate ${pct(wr, 0)}`)
  const tr = n(d, 'trades')
  add(['trades'], tr === null ? null : `${tr} trades`)
  const bp = n(d, 'avg_bp_util')
  add(['avg_bp_util'], bp === null ? null : `avg BP used ${pct(bp, 0)}`)
  const lev = n(d, 'max_gross_leverage')
  add(['max_gross_leverage'], lev === null ? null : `max leverage ${num(lev)}×`)
  for (const [k, v] of Object.entries(d)) {
    if (used.has(k) || v === null || v === undefined) continue
    const label = k.replace(/_/g, ' ')
    if (typeof v === 'number') out.push({ k, text: `${label} ${PCTISH.test(k) && Math.abs(v) <= 3 ? pct(v, 1) : Number.isInteger(v) ? String(v) : num(v)}`, tone: '' })
    else if (typeof v === 'boolean') v && out.push({ k, text: label, tone: 'neg' })
    else if (typeof v === 'string') out.push({ k, text: `${label}: ${v.length > 60 ? `${v.slice(0, 57)}…` : v}`, tone: '' })
  }
  return out
}

const PCTISH = /(dd|drawdown|cagr|return|util|rate|pct|share|excess|vol|weight|move)/i
