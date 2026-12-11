import type { AnyRun, Config, PfKey, PfRequest, PfRun, PortfolioConfig, RunSummary } from '../types'
import { decimals, isNumeric, pfInstallers, type FieldSpec } from './fields'

/** Numeric portfolio fields, from /api/meta (optlab/fieldmeta.py); `weight` is a holding's, not a config field. */
export const PF_FIELDS: Partial<Record<PfKey | 'weight', FieldSpec>> = {
  weight: { label: 'Weight', short: 'weight', min: 0, max: 1, step: 0.01, scale: 100, suffix: '%', hardMax: 2 },
}

export const PF_LABEL: Partial<Record<PfKey | 'options', string>> = { options: 'overlay' }

pfInstallers.push((p) => {
  for (const [k, f] of Object.entries(p.portfolio)) {
    PF_LABEL[k as PfKey] = f.short
    if (isNumeric(f)) PF_FIELDS[k as PfKey] = f
  }
})

/** Suggested sweep ranges for the numeric portfolio fields, [from, to, step]. */
export const PF_SWEEPABLE: Record<string, [number, number, number]> = {
  leverage: [1, 2, 0.1],
  drift_pct: [2, 20, 2],
  cost_bps: [0, 30, 5],
  margin_spread: [0, 0.04, 0.005],
}

export const REBALANCE_LABEL: Record<string, string> = {
  none: 'None', monthly: 'Monthly', quarterly: 'Quarterly', yearly: 'Yearly', drift: 'Drift',
}

/** Short labels for the segmented control, which is narrow on a phone and in the sidebar. */
export const REBALANCE_SHORT: Record<string, string> = {
  none: 'None', monthly: 'Month', quarterly: 'Quarter', yearly: 'Year', drift: 'Drift',
}

export const PF_MARGIN_EXPLAIN: Record<string, string> = {
  reg_t: 'Stock needs 50% of its value to open (initial) and 25% to hold (maintenance). Short options use the Reg-T naked formula.',
  pm: 'Stock needs the stress move × its value. Options need their worst loss over ± that move.',
  cash: 'No margin loan and no naked options: leverage stays at 1.0× and short puts are cash-secured.',
}

export function fmtPf(k: PfKey | 'weight', v: number | null | undefined): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return 'off'
  const f = PF_FIELDS[k]
  if (!f) return String(v)
  const d = v * (f.scale ?? 1)
  const digits = f.int ? 0 : decimals(f.step * (f.scale ?? 1))
  const s = Number(d.toFixed(digits)).toLocaleString('en-US', { maximumFractionDigits: digits })
  const suf = f.suffix?.startsWith('%') ? '%' : f.unit ? (f.unit === '×' ? '×' : ` ${f.unit}`) : ''
  return `${f.prefix ?? ''}${s}${suf}`
}

export const sumWeights = (pf: PortfolioConfig) => pf.holdings.reduce((a, h) => a + (h.weight || 0), 0)

/** "SPY 60 / IEF 40", the same short form the server uses for run lists. */
export function holdingsString(pf: Pick<PortfolioConfig, 'holdings'>, max = 4): string {
  if (!pf.holdings.length) return 'cash'
  const parts = pf.holdings.slice(0, max).map((h) => `${h.symbol} ${trimPct(h.weight)}`)
  if (pf.holdings.length > max) parts.push(`+${pf.holdings.length - max}`)
  return parts.join(' / ')
}

function trimPct(w: number) {
  return String(Number((w * 100).toFixed(1)))
}

/** The request body for the portfolio endpoints. The overlay borrows the account settings from the portfolio. */
export function pfRequest(pf: PortfolioConfig, overlay: Config | null, overlayOn: boolean): PfRequest {
  return {
    portfolio: pf,
    options:
      overlayOn && overlay
        ? {
            ...overlay,
            start: pf.start,
            end: pf.end,
            capital: pf.capital,
            margin_model: pf.margin_model,
            pm_move: pf.pm_move,
            margin_call: pf.margin_call,
          }
        : null,
  }
}

function same(a: unknown, b: unknown): boolean {
  if (typeof a === 'number' && typeof b === 'number') return Math.abs(a - b) <= 1e-9
  if (a && b && typeof a === 'object') return JSON.stringify(a) === JSON.stringify(b)
  return (a ?? null) === (b ?? null)
}

/** Labels of the settings that differ between a portfolio run's config and the builder. */
export function diffPf(a: PfRequest, b: PfRequest): string[] {
  const out: string[] = []
  const keys = new Set([...Object.keys(a.portfolio), ...Object.keys(b.portfolio)]) as Set<PfKey>
  for (const k of keys) if (!same(a.portfolio[k], b.portfolio[k])) out.push(PF_LABEL[k] ?? k)
  if (!a.options !== !b.options) out.push('overlay')
  else if (a.options && b.options) {
    const ks = new Set([...Object.keys(a.options), ...Object.keys(b.options)]) as Set<keyof Config>
    for (const k of ks) if (!same(a.options[k], b.options[k])) out.push(`overlay ${k.replace(/_/g, ' ')}`)
  }
  return out
}

export const isPf = (r: AnyRun | null | undefined): r is PfRun => r?.kind === 'portfolio'
export const isPfSummary = (r: RunSummary) => r.kind === 'portfolio'

export function runCapital(r: AnyRun): number {
  return isPf(r) ? r.config.portfolio.capital : r.config.capital
}

export function benchName(r: AnyRun): string {
  return isPf(r) ? r.config.portfolio.benchmark : r.config.ticker
}

/** 'covered calls on all holdings' / 'covered calls on AAPL, MSFT' for a covered call, else `TICKER Structure`. */
export function overlayWhat(o: Config): string {
  if (o.structure === 'Covered call' || o.structure === 'Collar') {
    const u = o.cc_underlyings ?? 'all'
    const what = o.structure === 'Collar' ? (o.collar_put_mode === 'zero_cost' ? 'zero-cost collars' : 'collars') : 'covered calls'
    return `${what} on ${u === 'all' ? 'all holdings' : u.join(', ')}`
  }
  const pu = o.put_underlyings ?? 'none'
  if (o.structure === 'Short put' && pu !== 'none') {
    return `short puts on ${pu === 'all' ? 'all holdings' : pu.join(', ')}${o.put_assigned === 'hold' ? ', assigned and held' : ''}`
  }
  return `${o.ticker} ${o.structure}`
}

/** One line describing what a run traded. */
export function runWhat(r: AnyRun): string {
  if (!isPf(r)) return `${r.config.ticker} · ${r.config.structure}`
  const o = r.config.options
  return `${holdingsString(r.config.portfolio, 3)}${o ? ` + ${overlayWhat(o)}` : ''}`
}

export function runStartEnd(r: AnyRun): [string, string] {
  return isPf(r) ? [r.config.portfolio.start, r.config.portfolio.end] : [r.config.start, r.config.end]
}

export function runSlug(r: AnyRun): string {
  const s = isPf(r)
    ? `portfolio-${r.config.portfolio.holdings.map((h) => h.symbol).slice(0, 4).join('_') || 'cash'}`
    : `${r.config.ticker}-${r.config.structure}`
  return `optlab-${s.toLowerCase().replace(/\s+/g, '_')}-${r.id}`
}
