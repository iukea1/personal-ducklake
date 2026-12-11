import type { Config, Mode, PortfolioConfig, Stats } from '../types'

/** Token usage of one call, or of today when it comes from /status. */
export interface Usage {
  input_tokens?: number
  output_tokens?: number
  cache_read_input_tokens?: number
  calls?: number
  est_cost_usd?: number
}

export interface AssistantStatus {
  available: boolean
  model?: string
  reason?: string | null
  usage_today?: Usage
  limits?: Record<string, unknown>
  improve_running?: boolean
  improve_set?: string | null
}

export interface QuestionOption {
  label: string
  value: unknown
}

export interface Question {
  field: string
  question: string
  options: QuestionOption[]
  default: unknown
}

export interface Draft {
  options: Partial<Config> | null
  portfolio: Partial<PortfolioConfig> | null
  /** some servers carry the overlay switch explicitly */
  overlay?: boolean
}

/** /parse and /answer both return this. */
export interface DraftResponse {
  mode: Mode
  draft: Draft
  filled: string[]
  assumed: string[]
  questions: Question[]
  usage?: Usage | null
  unclear?: string[]
  problems?: string[]
  /** no questions and no problems */
  ready?: boolean
}

export interface ImproveStatus {
  text: string
  done: number
  total: number
}

export interface Variant {
  title: string
  source: string
  changes: Record<string, unknown>
  run_id: string | null
  stats: Stats | null
  error?: string | null
  rationale?: string | null
}

/** One row of the server's variant_compare view. Column names are read defensively (see rank.ts). */
export type RankRow = Record<string, unknown>

export interface ImproveResult {
  set_id: string
  baseline_run_id: string
  ranking: RankRow[]
  winner_run_id: string | null
  robust: boolean
  beats_spy: boolean
  diagnostics: Record<string, unknown>
  variants?: Variant[]
  explain?: { text: string; usage?: Usage | null; cached?: boolean } | null
  ideas?: { status: 'ran' | 'skipped' | 'off' | string; reason?: string | null; count?: number } | null
  seconds?: number
  created_at?: string
  usage?: Usage | null
}
