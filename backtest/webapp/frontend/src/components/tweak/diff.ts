/** What the builder changed vs a baseline run's config, as human-readable items (diff chips), plus sweep ranges. */
import { decimals, diffConfig, ENTRY_LABEL, FIELDS, fieldLabel, fmtField, MARGIN_LABEL, SIZING_LABEL } from '../../lib/fields'
import { fmtPf, holdingsString, PF_FIELDS, PF_LABEL, PF_SWEEPABLE, REBALANCE_LABEL } from '../../lib/portfolio'
import { COVERED_ONLY_SWEEP, NOT_COVERED_SWEEP } from '../results/SweepTab'
import type { Config, ConfigKey, Meta, PfKey, PfRequest } from '../../types'

export type Scope = 'options' | 'portfolio' | 'overlay' | 'overlay_on'

export interface DiffItem {
  id: string
  scope: Scope
  field: string
  label: string
  from: string
  to: string
  /** the sweep param (`take_profit_pct`, `portfolio.leverage`, `options.put_delta`) when the field is sweepable */
  sweepParam: string | null
  /** the draft's value, for centring a sweep */
  value: number | null
}

/** Overlay fields the portfolio sets (pfRequest / overlay_config), so a difference in them is not the user's. */
const OVERLAY_FROM_PF = ['start', 'end', 'capital', 'margin_model', 'pm_move', 'margin_call', 'interest_on_cash']

const cap = (s: string) => (s ? s[0].toUpperCase() + s.slice(1) : s)

export function optLabel(k: string): string {
  return FIELDS[k as ConfigKey]?.label ?? cap(fieldLabel(k))
}

export function pfLabel(k: string): string {
  return PF_FIELDS[k as PfKey]?.label ?? cap(PF_LABEL[k as PfKey] ?? k.replace(/_/g, ' '))
}

export function optValue(k: string, v: unknown): string {
  if (v === null || v === undefined) return 'off'
  if (typeof v === 'boolean') return v ? 'on' : 'off'
  if (typeof v === 'number') return FIELDS[k as ConfigKey] ? fmtField(k, v) : String(Number(v.toFixed(6)))
  if (Array.isArray(v)) return v.length ? v.join(', ') : 'none'
  if (typeof v === 'string') {
    const m = k === 'entry_freq' ? ENTRY_LABEL : k === 'sizing' ? SIZING_LABEL : k === 'margin_model' ? MARGIN_LABEL : null
    return m?.[v] ?? v.replace(/_/g, ' ')
  }
  return JSON.stringify(v)
}

function pfValue(k: string, v: unknown): string {
  if (k === 'holdings' && Array.isArray(v)) return holdingsString({ holdings: v as PfRequest['portfolio']['holdings'] }, 4)
  if (k === 'rebalance' && typeof v === 'string') return REBALANCE_LABEL[v] ?? v
  if (typeof v === 'number' && PF_FIELDS[k as PfKey]) return fmtPf(k as PfKey, v)
  return optValue(k, v)
}

function same(a: unknown, b: unknown): boolean {
  if (typeof a === 'number' && typeof b === 'number') return Math.abs(a - b) <= 1e-9
  if (a && b && typeof a === 'object') return JSON.stringify(a) === JSON.stringify(b)
  return (a ?? null) === (b ?? null)
}

const isCovered = (meta: Meta, o: Config | null) => !!o && !!meta.structures.find((s) => s.name === o.structure)?.portfolio_only

/** Options fields a sweep can vary for this config (the Sweep tab's list). */
export function optionsSweepable(meta: Meta, k: string): boolean {
  return !!meta.sweepable[k] && !COVERED_ONLY_SWEEP.includes(k)
}

export function overlaySweepable(meta: Meta, k: string, overlay: Config | null): boolean {
  if (!meta.sweepable[k]) return false
  return !(isCovered(meta, overlay) ? NOT_COVERED_SWEEP : COVERED_ONLY_SWEEP).includes(k)
}

export function diffOptions(meta: Meta, base: Config, draft: Config): DiffItem[] {
  return diffConfig(base, draft).map((k) => ({
    id: k,
    scope: 'options',
    field: k,
    label: optLabel(k),
    from: optValue(k, base[k]),
    to: optValue(k, draft[k]),
    sweepParam: optionsSweepable(meta, k) ? k : null,
    value: typeof draft[k] === 'number' ? (draft[k] as number) : null,
  }))
}

export function diffPortfolio(meta: Meta, base: PfRequest, draft: PfRequest): DiffItem[] {
  const out: DiffItem[] = []
  const bp = base.portfolio as unknown as Record<string, unknown>
  const dp = draft.portfolio as unknown as Record<string, unknown>
  for (const k of new Set([...Object.keys(bp), ...Object.keys(dp)])) {
    if (bp[k] === undefined || dp[k] === undefined || same(bp[k], dp[k])) continue
    out.push({
      id: `portfolio.${k}`,
      scope: 'portfolio',
      field: k,
      label: pfLabel(k),
      from: pfValue(k, bp[k]),
      to: pfValue(k, dp[k]),
      sweepParam: PF_SWEEPABLE[k] ? `portfolio.${k}` : null,
      value: typeof dp[k] === 'number' ? (dp[k] as number) : null,
    })
  }
  if (!base.options !== !draft.options) {
    out.push({
      id: 'overlay_on', scope: 'overlay_on', field: 'options', label: 'Options overlay',
      from: base.options ? base.options.structure : 'off', to: draft.options ? draft.options.structure : 'off',
      sweepParam: null, value: null,
    })
  } else if (base.options && draft.options) {
    const covered = isCovered(meta, draft.options) || (draft.options.put_underlyings ?? 'none') !== 'none'
    for (const k of diffConfig(base.options, draft.options)) {
      if (OVERLAY_FROM_PF.includes(k) || (k === 'ticker' && covered)) continue
      out.push({
        id: `options.${k}`,
        scope: 'overlay',
        field: k,
        label: `Overlay · ${optLabel(k)}`,
        from: optValue(k, base.options[k]),
        to: optValue(k, draft.options[k]),
        sweepParam: overlaySweepable(meta, k, draft.options) ? `options.${k}` : null,
        value: typeof draft.options[k] === 'number' ? (draft.options[k] as number) : null,
      })
    }
  }
  return out
}

/** The sweep range for a param: [from, to, step] (the suggested range when the field has no value). */
export function suggestedRange(meta: Meta, param: string): [number, number, number] | null {
  const [scope, f] = param.includes('.') ? param.split('.') : ['options', param]
  if (scope === 'portfolio') return PF_SWEEPABLE[f] ?? null
  return meta.sweepable[f] ?? null
}

/** A range of about seven values centred on `v`, on the suggested step, kept inside the suggested lower bound. */
export function rangeAround(r: [number, number, number], v: number | null): [number, number, number] {
  const [lo, hi, step] = r
  if (v === null || !Number.isFinite(v) || !(step > 0)) return r
  const d = Math.max(decimals(step), decimals(v)) + 2
  const round = (x: number) => Number(x.toFixed(d))
  const from = round(Math.max(Math.min(lo, v), v - 3 * step))
  const to = round(Math.max(from, Math.min(Math.max(hi, v), v + 3 * step)))
  return [from, to, step]
}

/** The human label of a sweep param, for buttons ("Sweep take profit"). */
export function sweepParamLabel(param: string): string {
  const [scope, f] = param.includes('.') ? param.split('.') : ['', param]
  return scope === 'portfolio' ? pfLabel(f) : scope === 'options' ? `Overlay · ${optLabel(f)}` : optLabel(f)
}
