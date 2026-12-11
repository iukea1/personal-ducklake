import { req } from '../../api'
import type { SweepRow } from '../../types'

/* Exposure tab endpoints (webapp/exposure.py; webapp/API.md "Exposure"): greeks from the audit journal and the
   capacity-curve plan. The curve's points go through the existing sweep endpoints, one value per request. */

export type GreekKey = 'delta_usd' | 'delta_shares' | 'gamma_usd_1pct' | 'gamma_shares' | 'vega_usd' | 'theta_usd'
type Arr = (number | null)[]

export interface GreeksSummary {
  leg_days: number
  bar: number
  stale: number
  model: number
  no_iv: number
  carried: number
  intrinsic: number
  iv_vs_engine_max_abs: number | null
  symbols: string[]
  pricing_model: string
  seconds: number
  no_iv_examples?: { date: string; contract: string; how: string; mark: number; S: number; strike: number; T_days: number; intrinsic: number | null; iv_source: string }[]
}

export interface GreeksSeries {
  run_id: string
  kind: 'options' | 'portfolio'
  dates: string[]
  drawdown: Arr
  equity: Arr
  total: Record<GreekKey | 'option_delta_usd' | 'stock_delta_usd' | 'option_delta_shares' | 'stock_delta_shares', Arr>
  by_symbol: Record<string, Record<GreekKey | 'stock_delta_shares', Arr>>
  counts: Record<'legs' | 'bar' | 'stale' | 'model' | 'no_iv' | 'carried' | 'intrinsic', number[]>
  summary: GreeksSummary
  conventions: Record<string, string>
}

export interface GreekLeg {
  pid: number
  symbol: string
  contract: string
  kind: 'P' | 'C'
  side: number
  qty: number
  mult: number
  mark: number
  how: 'bar' | 'stale' | 'model'
  bar_date: string | null
  S: number
  strike: number
  T: number
  r: number
  q: number
  iv: number | null
  iv_solved: number | null
  iv_used: number | null
  iv_source: 'mark' | 'carried' | 'engine' | 'intrinsic'
  delta: number
  gamma: number
  vega: number
  theta: number
  delta_shares: number
  delta_usd: number
  gamma_shares: number
  gamma_usd_1pct: number
  vega_usd: number
  theta_usd: number
}

export interface GreeksDay {
  run_id: string
  date: string
  legs: GreekLeg[]
  total: Record<string, number>
  by_symbol: Record<string, Record<string, number>>
}

export interface CapacityPlan {
  run_id: string
  kind: 'options' | 'portfolio'
  capital: number
  points: number[]
  range: string
  median_entry_units: number | null
  symbols: string[]
  frictions: {
    max_volume_pct: number
    impact_coef: number
    by_symbol: Record<string, { class: string; impact_coef: number; source: string }>
    source: string
    mixed_classes: boolean
    note: string | null
  }
  run_frictions: { max_volume_pct: number | null; impact_coef: number | null; fee_pct: number | null; slippage_pct: number | null }
  request: { url: string; param: string; body: Record<string, unknown> }
  estimate: { runs: number; seconds_per_run: number; seconds: number; basis: string }
  linear_estimate: { median: number | null; p5: number | null; pct: number | null } | null
  assumptions: string[]
}

/** A sweep row with the capacity columns the sweep endpoints add (optlab/capacity_curve.sweep_extra). */
export interface CapacityRow extends SweepRow {
  capital: number
  final_equity: number | null
  pnl: number | null
  units_traded: number
  contracts_capped: number | null
  entries_capped: number | null
  capped_share: number | null
  impact_cost: number | null
  impact_share: number | null
  /** portfolio runs: impact cost / (options P&L + impact cost) */
  impact_share_options?: number | null
  avg_fill_volume_share: number | null
  partial_exits: number | null
  exits_deferred: number | null
  /** client-side: seconds this point took */
  seconds?: number
}

const enc = encodeURIComponent

export const exposureApi = {
  greeks: (id: string, signal?: AbortSignal) => req<GreeksSeries>('GET', `/api/runs/${enc(id)}/greeks`, undefined, signal),
  greeksDay: (id: string, date: string, signal?: AbortSignal) =>
    req<GreeksDay>('GET', `/api/runs/${enc(id)}/greeks?date=${enc(date)}`, undefined, signal),
  capacityPlan: (id: string, points: number, signal?: AbortSignal) =>
    req<CapacityPlan>('GET', `/api/runs/${enc(id)}/capacity?points=${points}`, undefined, signal),
  /** One capacity point through the run's sweep endpoint (POST /api/sweep or /api/portfolio/sweep). */
  sweepPoint: (plan: CapacityPlan, capital: number, signal?: AbortSignal) =>
    req<{ param: string; rows: CapacityRow[] }>('POST', plan.request.url, { ...plan.request.body, param: plan.request.param, values: [capital] }, signal),
}

/** The capital where CAGR first falls to half of the smallest account's (log-interpolated); mirrors
 *  optlab/capacity_curve.half_return. null when the smallest point's CAGR is <= 0. */
export function halfReturn(rows: CapacityRow[]): { capital: number | null; ref: number; beyond: boolean } | null {
  const rs = rows.filter((r) => r.cagr !== null && r.value > 0).sort((a, b) => a.value - b.value)
  if (!rs.length || (rs[0].cagr ?? 0) <= 0) return null
  const ref = rs[0].cagr as number
  const half = ref / 2
  for (let i = 1; i < rs.length; i++) {
    const a = rs[i - 1]
    const b = rs[i]
    if ((b.cagr as number) <= half) {
      const ya = a.cagr as number
      const yb = b.cagr as number
      const f = ya !== yb ? (ya - half) / (ya - yb) : 1
      const la = Math.log(a.value)
      const lb = Math.log(b.value)
      return { capital: Math.exp(la + f * (lb - la)), ref, beyond: false }
    }
  }
  return { capital: null, ref, beyond: true }
}
