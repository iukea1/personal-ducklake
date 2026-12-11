import { req } from '../../api'
import type { BaseRun, Config, PfRun, Run } from '../../types'

/* Intraday visuals of a saved run (webapp/intraday_api.py; contract in webapp/API.md "Intraday"). */

const enc = encodeURIComponent

export type Fill = {
  price: number | null
  ref_price: number | null
  minute: number | null
  et: string | null
  date: string
  seq: number
  kind: string
  rule: string | null
  action: string | null
  qty: number | null
  contract: string | null
  source_table: string | null
  field: string | null
  value: number | null
}

export type PathMarker = {
  kind: 'entry' | 'exit'
  idx: number
  pnl: number | null
  date: string
  et: string
  per_share: number | null
  reason?: string
  qty?: number
  rows: Fill[]
}

export type TradePath = {
  run_id: string
  trade_id: number
  symbol: string | null
  qty: number
  credit: number
  exit_cost: number | null
  pnl: number
  exit_reason: string | null
  entry_date: string
  exit_date: string | null
  basis: number
  legs: { contract: string; side: number; label: string; kind: string; strike: number; expiration: string }[]
  fill_resolution: string
  minute_price: string
  trigger: string
  resolution_min: number
  points: {
    t: string[]
    session: string[]
    m: number[]
    pnl: number[]
    lo: number[]
    hi: number[]
    legs: number[][]
    trail: (number | null)[]
    flag: ('minute' | 'partial' | 'quiet' | 'daily')[]
    under: (number | null)[]
  }
  markers: PathMarker[]
  levels: { tp: number | null; sl: number | null; tp_pct: number | null; sl_pct: number | null; trailing_pct: number | null }
  sessions: { date: string; flag: string; bars: number }[]
  underlying: { symbol: string | null; source: string | null; bar_minutes: number | null; note: string | null }
  coverage: {
    sessions: number
    minute_sessions: number
    daily_sessions: number
    bars: number
    pct: number | null
    gold: { option_intraday_daily: boolean; stock_bars_1h: boolean }
  }
  journal: boolean
  seconds: number
  lake_seconds: number
}

export type Excursion = {
  id: number
  symbol: string | null
  legs: string
  entry_date: string
  exit_date: string | null
  exit_reason: string
  qty: number
  credit: number
  basis: number
  premium_usd: number
  pnl: number
  pnl_gross: number | null
  pnl_pct: number | null
  mae: number
  mfe: number
  mae_pct: number | null
  mfe_pct: number | null
  mae_at: string
  mfe_at: string
  method: string
  legs_n: number
  entry_et: string
  exit_et: string
  sessions: number
  minute_sessions: number
}

export type Excursions = {
  run_id: string
  trades: Excursion[]
  coverage: {
    sessions: number
    minute_sessions: number
    pct: number | null
    trades_full_minute?: number
    trades_no_minute?: number
    multi_leg_mode?: string | null
    journal?: boolean
  }
  sources: Record<string, string>
  tp_pct: number | null
  sl_pct: number | null
  trailing_pct: number | null
  fill_resolution?: string
  trigger?: string
  seconds: number
  lake_seconds?: number
  cached?: boolean
}

export type MonthCov = { month: string; sessions: number; minute_sessions: number; pct: number }

export type Coverage = {
  roots: string[]
  months: MonthCov[]
  sessions: number
  minute_sessions: number
  pct: number | null
  first_minute_session: string | null
  last_minute_session: string | null
  suggested: { start: string; end: string; months: number } | null
  gold: { option_intraday_daily: boolean; stock_bars_1h: boolean }
  run_start: string
  run_end: string
  entry_time: string | null
  exit_time: string | null
  fill_resolution: string
  time_grid: string[]
  time_sweepable: Record<string, [number, number, number]>
}

export const intradayApi = {
  path: (runId: string, tid: number, signal?: AbortSignal) =>
    req<TradePath>('GET', `/api/runs/${enc(runId)}/trades/${tid}/intraday`, undefined, signal),
  excursions: (runId: string, refresh = false, signal?: AbortSignal) =>
    req<Excursions>('GET', `/api/runs/${enc(runId)}/excursions${refresh ? '?refresh=true' : ''}`, undefined, signal),
  coverage: (runId: string, signal?: AbortSignal) =>
    req<Coverage>('GET', `/api/runs/${enc(runId)}/intraday/coverage`, undefined, signal),
}

/** The options settings of a run (an options run's config, a portfolio run's overlay), or null. */
export function optionsConfig(run: BaseRun): (Config & Record<string, unknown>) | null {
  const r = run as Run | PfRun
  if (r.kind === 'portfolio') return (r.config.options as (Config & Record<string, unknown>) | null) ?? null
  return (r as Run).config as Config & Record<string, unknown>
}

export function runKind(run: BaseRun): 'options' | 'portfolio' {
  return (run as { kind?: string }).kind === 'portfolio' ? 'portfolio' : 'options'
}

/** '10:00' <-> 600 (ET minutes after midnight: the sweep value of entry_time / exit_time). */
export const hhmmToMin = (s: string) => {
  const [h, m] = s.split(':').map(Number)
  return h * 60 + m
}
export const minToHhmm = (v: number) => `${String(Math.floor(v / 60)).padStart(2, '0')}:${String(v % 60).padStart(2, '0')}`
