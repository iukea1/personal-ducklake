/* GET /api/runs/{id}/anatomy (webapp/anatomy.py; webapp/API.md "Anatomy"). */
import type { JRow } from '../journal/JournalTab'

export type WfBar = {
  id: string
  label: string
  value: number
  rows: number
  kinds: Record<string, number>
  definition: string
  end?: Record<string, number>
}

export type Waterfall = {
  start_equity: number
  final_equity: number
  final_equity_stats: number | null
  bars: WfBar[]
  sum_bars: number
  residual: number
  residual_stats: number | null
  friction_approx_rows: number
  identity: string
}

export type BpMarker = { date: string; type: string; detail: string | null; seq?: number }

export type Bp = {
  dates: string[]
  equity: number[]
  bp_used: number[]
  bp_available: number[]
  cover_credit: number[] | null
  options: number[]
  stock: number[]
  per_underlying: boolean
  by?: Record<string, { options: number[]; stock: number[] }>
  unattributed?: number[] | null
  unattributed_max?: number
  markers: BpMarker[]
}

export type TlItem = {
  key: number
  id: number
  symbol: string
  entry: string
  exit: string | null
  pnl: number
  qty: number | null
  legs: string
  exit_reason: string
  entry_reason: string | null
  chain: number | null
  roll_n: number | null
  mark: string | null
  open: boolean
}

export type TradeTl = {
  lanes: string[]
  items: TlItem[]
  links: { from: number; to: number; chain: number; n: number }[]
  start: string | null
  end: string | null
}

export type GuardLane = { id: string; label: string; count: number; contracts_cut: number | null; by_reason: Record<string, number> }
/** The decisions of one lane on one session (n of them; seqs = their journal rows). */
export type GuardItem = { lane: string; date: string; n: number; reasons: string[]; symbols: string[]; seqs: number[]; cut: number | null; detail: string }

export type UniPeriod = {
  start: string
  end: string | null
  signal_date: string | null
  members: string[]
  weights: Record<string, number>
  adds: string[]
  drops: string[]
}

export type UniTl = {
  label: string | null
  symbols: string[]
  periods: UniPeriod[]
  cuts: { symbol: string; date: string; segment_end: string | null; later_periods: number | null; source: string }[]
  delistings: { symbol: string; date: string; reason: string; value: number }[]
  reconstitutions: number | null
  turnover_names: number | null
}

export type Anatomy = {
  run_id: string
  kind: string
  start: string | null
  end: string | null
  waterfall: Waterfall
  bp: Bp
  trades: TradeTl
  guardrails: { lanes: GuardLane[]; items: GuardItem[] }
  universe: UniTl | null
  journal_ok: boolean | null
  /** box spreads: how the legs were priced (modeled at Treasury + spread, or market closes) */
  pricing_note?: string | null
}

export type BarRows = {
  bar: string
  total: number
  amount: number
  rows: (JRow & { amount: number })[]
  end?: { label: string; amount: number }
  marks?: { pid: number; symbol: string; contract: string; side: number; qty: number; mark: number; how: string; value: number }[]
}
