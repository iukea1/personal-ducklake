/* Shapes of the Optlab API responses this app reads (webapp/API.md). Only the fields used here. */
import type { FieldMetaPayload } from './fields'

export type Num = number | null

export interface Trade {
  id: number
  symbol?: string
  entry_date: string
  exit_date: string
  expiration: string
  legs: string
  contracts?: string
  qty: number
  dte?: number
  entry_S?: Num
  exit_S?: Num
  entry_premium: Num
  exit_cost: Num
  pnl: number
  fees?: Num
  days_held?: Num
  exit_reason: string
  entry_reason?: string
  roll_chain?: number
  roll_n?: number
}

export interface Series {
  date: string[]
  equity: Num[]
  benchmark: Num[]
  drawdown: Num[]
  bench_drawdown: Num[]
  bp_util: Num[]
  margin?: Num[]
  open?: Num[]
  options_pnl_cum?: Num[]
  stock_value?: Num[]
  cash?: Num[]
}

export interface Report {
  rf?: number
  metrics?: Record<string, number | string | null>
  drawdowns?: { start: string; valley: string; end: string; days: number; max_drawdown: number; recovered: boolean }[]
  error?: string
}

export interface Run {
  id: string
  kind?: 'options' | 'portfolio'
  label: string | null
  created_at: string
  seconds?: number
  lake_snapshot?: number
  config: Record<string, unknown>
  stats: Record<string, number | null>
  series: Series
  monthly: { year: number; month: number; ret: number }[]
  yearly: { year: number; ret: number; bench: number }[]
  trades: Trade[]
  exit_reasons: { reason: string; count: number; pnl: number }[]
  data_quality: Record<string, unknown>
  rules: { rule: string; setting: string }[]
  attribution?: Record<string, number>
  warnings?: string[]
  journal_summary?: Record<string, unknown> | null
  report?: Report
  /** portfolio runs: weekly weights per holding (+ cash, options) */
  holdings_series?: { date: string[]; weights: Record<string, Num[]> }
  /** covered-call overlays: one row per underlying, then TOTAL */
  cc_holdings?: ({ symbol: string; never_traded?: string | null } & Record<string, unknown>)[]
}

export interface RunSummary {
  id: string
  kind: 'options' | 'portfolio'
  label: string | null
  created_at: string
  ticker: string | null
  structure: string | null
  start: string
  end: string
  holdings?: string
  total_return: Num
  cagr: Num
  max_drawdown: Num
  sharpe: Num
  trades: Num
  origin?: string
  improve_set?: string
}

export interface Brief {
  id: string
  label: string | null
  created_at: string
  kind: string
  start: string | null
  end: string | null
  capital: number
  final_equity: Num
  bench_symbol: string
  bench_final: Num
  total_return: Num
  bench_total_return: Num
  max_drawdown: Num
  bench_max_drawdown: Num
  sharpe: Num
  trades: Num
  vs_bench: Num
  beat_bench: boolean | null
}

export interface Stretch {
  dollars: number
  pct: number
  peak_date: string | null
  peak: number
  trough_date: string | null
  trough: number
  recovered_date: string | null
  days: number
}

export interface Answers {
  start: 'shares' | 'cash'
  ticker: string
  strategy: StrategyKey
  risk: 'cautious' | 'balanced' | 'bold'
  capital?: number
}

export type StrategyKey = 'put_overlay' | 'covered_call' | 'collar' | 'cash_put' | 'margin_put' | 'strangle' | 'put_spread'

export interface Goal {
  id: string
  title: string
  blurb: string
  answers: Answers
  latest: Brief | null
}

export interface Regime {
  start: string
  end: string
  label: string
  spy_return?: number
  spy_max_drawdown?: number
  spy_max_drawdown_date?: string
  vix_max?: number
  vix_max_date?: string
  vix_median?: number
  vix_days_over_30?: number
  sessions?: number
  spx_worst_drawdown?: number
  bear_market?: boolean
  last_bear_before?: string | null
  spy_error?: string
  regime_error?: string
}

export interface Context {
  run_id: string
  brief: Brief
  worst_stretch: Stretch | null
  bench_worst_stretch: Stretch | null
  worst_trade: { id: number; pnl: number; entry_date: string; exit_date: string; legs: string; qty: number } | null
  attribution: {
    rows: { key: string; label: string; value: number }[]
    total: Num
    sum?: number
    bench_symbol: string
    bench_gain?: number
    gain?: number
  }
  regime: Regime
}

export interface Landing {
  showcase:
    | (Brief & {
        worst_stretch: Stretch | null
        worst_trade: { id: number; pnl: number; entry_date: string; exit_date: string } | null
        journal_ok: boolean | null
        journal_rows: number | null
      })
    | null
  ideas: {
    tested: number
    trailed: number
    rows: { goal: string; title: string; run_id: string; total_return: Num; bench_total_return: Num; bench_symbol: string; beat_bench: boolean | null }[]
  }
  scale: {
    saved_runs: number
    simulated_trades: number
    regime_sessions?: number
    regime_start?: string
    regime_end?: string
    options_start?: string
  }
}

export interface CompareRow extends Brief {
  origin: string
  improve_set: string | null
  this: boolean
}

export interface Compare {
  run_id: string
  family: Record<string, string | null>
  runs: CompareRow[]
  bench: { symbol: string; total_return: Num; max_drawdown: Num; sharpe: Num }
  tested: number
  beat_bench: number
}

export interface RegimeRow {
  bucket: string
  trades: number
  win_rate: Num
  pnl: number
  avg_pnl: Num
  pnl_share: Num
}

export interface Regimes {
  run_id: string
  total: { trades: number; pnl: number; win_rate: Num }
  regime_through: string | null
  dimensions: { vix: RegimeRow[]; term: RegimeRow[]; event: RegimeRow[] }
}

export interface JournalRow {
  date: string
  seq: number
  kind: string
  symbol: string | null
  contract: string | null
  pid: number | null
  leg: string | null
  action: string | null
  qty: Num
  price: Num
  ref_price: Num
  rule: string | null
  cash_delta: Num
  reason: string | null
  detail: string | null
  source?: Record<string, unknown> | null
}

export interface JournalPage {
  total: number
  rows: JournalRow[]
}

export interface Leg {
  contract: string
  expiration?: string
  close?: Num
  kind: 'P' | 'C'
  side: number
  role: string
  strike: number
  price: number
  delta: Num
  iv: Num
  volume: Num
}

export interface OptPreview {
  ok: boolean
  reason?: string
  date: string
  pricing_note?: string | null
  r_box?: Num
  expiration?: string
  dte?: number
  spot?: number
  legs?: Leg[]
  credit?: number
  max_profit?: Num
  max_loss?: Num
  breakevens?: number[]
  pop?: Num
  margin_per_contract?: Num
  contracts_at_start?: number
  regime?: {
    vix?: Num
    vix_pct?: Num
    contango?: boolean | null
    iv_rank?: Num
    blocks?: { field: string; reason: string }[]
  } | null
}

export interface PfPreview {
  date: string
  capital: number
  holdings: { symbol: string; name: string | null; weight: number; price: Num; shares: number; value: number }[]
  stock_value: number
  cash: number
  buying_power_excess: number
  overlay: OptPreview | null
  loan?: number
  requirement?: { stock_initial: number; stock_maintenance: number }
  overlay_symbol?: string | null
  overlay_by_holding?: {
    symbol: string
    shares: number
    contracts: number
    ok: boolean
    reason: string | null
    strike?: Num
    delta?: Num
    credit?: Num
    premium?: Num
    expiration?: string | null
    dte?: Num
  }[]
  warnings: string[]
}

export interface TickerInfo {
  ticker: string
  spot: number
  last_date: string
  first_price_date: string
  options_start: string
  kind: string
}

export interface Premortem {
  ticker: string
  horizon_days: number
  start: string
  end: string
  history_start: string
  checks: {
    id: string
    side: 'down' | 'up'
    move: number
    all: { n: number; hits: number; share: Num }
    window: { n: number; hits: number; share: Num }
    monthly: { n: number; hits: number; dates: string[] }
  }[]
  worst_month: { month: string; ret: number } | null
  worst_move: { start: string; end: string; ret: number } | null
}

/* ---------------------------------------------------------------- advanced builder: /api/meta and bounds */

export interface StructureMeta {
  name: string
  category: 'sell' | 'buy'
  description: string
  portfolio_only?: boolean
  legs: { kind: 'P' | 'C'; side: number; role: string }[]
}

export interface Meta {
  options_start: string
  defaults: Record<string, unknown>
  structures: StructureMeta[]
  presets: { name: string; description: string; config: Record<string, unknown> }[]
  index_tickers?: Record<string, { name: string; options_start: string; note: string }>
  box_costs?: Record<string, unknown>
  regime?: { event_kinds: string[] }
  fields: FieldMetaPayload
  portfolio: {
    defaults: Record<string, unknown>
    presets: { name: string; description: string; portfolio: Record<string, unknown>; options: Record<string, unknown> | null }[]
  }
}

export interface SymbolBounds {
  symbol: string
  known: boolean
  name?: string | null
  kind?: 'index' | 'equity'
  has_options?: boolean
  first_price_date?: string | null
  last_price_date?: string | null
  delisted_on?: string | null
  options_start?: string
  note?: string | null
}

export interface Bounds {
  options_start: string
  stock_start: string | null
  last_session: string | null
  index_tickers: Record<string, { name: string; options_start: string; note: string }>
  symbols: Record<string, SymbolBounds>
}

export interface SymbolHit {
  symbol: string
  name: string | null
  has_options: boolean | null
  first_price_date: string | null
  last_price_date: string | null
  delisted_on: string | null
  note?: string | null
  options_start?: string | null
}

export interface Capacity {
  capital: number
  median_entry_units: Num
  frictions?: { max_volume_pct: Num; impact_coef: Num; source?: string }
  linear_estimate: { median: Num; p5: Num; pct?: Num } | null
  assumptions?: string[]
}
