import type { FieldMetaPayload } from './lib/fields'

export type WingMode = 'width' | 'delta'
export type EntryFreq = 'monthly' | 'weekly' | 'every_n' | 'daily'
export type Trigger = 'close' | 'intraday'
export type Sizing = 'bp_pct' | 'fixed' | 'risk_pct'
export type MarginModel = 'reg_t' | 'cash' | 'pm'

export interface Config {
  ticker: string
  start: string
  end: string
  structure: string
  put_delta: number
  call_delta: number
  wing_mode: WingMode
  /** $ beyond the main strike; Long / Short box spread: the box width K2 - K1 in points (wing_mode ignored) */
  wing_width: number
  wing_delta: number
  entry_freq: EntryFreq
  every_n: number
  target_dte: number
  dte_min: number
  dte_max: number
  monthly_only: boolean
  min_volume: number
  max_delta_miss: number
  take_profit_pct: number | null
  stop_loss_pct: number | null
  trigger: Trigger
  exit_sessions_before_expiry: number
  exit_at_dte: number | null
  max_hold_days: number | null
  exit_on_breach: boolean
  mark_missing: 'last' | 'model'
  sizing: Sizing
  bp_pct: number
  fixed_qty: number
  risk_pct: number
  margin_model: MarginModel
  pm_move: number
  max_contracts: number | null
  max_bp_util: number
  max_open: number | null
  min_credit: number
  iv_min: number | null
  iv_max: number | null
  trend_sma: number | null
  avoid_earnings: boolean
  dd_pause_pct: number | null
  /** market-regime guard rails (entry session's close; all off by default) */
  vix_min: number | null
  vix_max: number | null
  require_contango: boolean
  /** 0-100 */
  vix_pct_max: number | null
  /** 0-100 */
  iv_rank_min: number | null
  iv_rank_max: number | null
  avoid_events: EventKind[]
  event_window: EventWindow
  margin_call: 'liquidate' | 'flag'
  capital: number
  fee_pct: number
  commission: number
  slippage_pct: number
  /** volume-aware fills: entry and exit fills at most this share (0-1) of the leg's bar volume; null = off */
  max_volume_pct: number | null
  /** square-root impact: impact_coef x price x sqrt(qty / bar volume) per leg and fill; 0 = off */
  impact_coef: number
  /** 'rule': short single-leg options assigned early (dividend for calls, carry for puts) */
  early_assignment: 'off' | 'rule'
  early_assign_dte: number
  early_assign_itm: number
  /** margin policy and risk controls (Guard rails: Margin calls & risk) */
  maint_rate: number | null
  margin_buffer: number
  liquidation_order: 'largest_req' | 'least_profitable' | 'stock_first' | 'options_first'
  liquidate_to: number | null
  margin_warn_pct: number | null
  portfolio_dd_stop: number | null
  dd_stop_scope: 'options' | 'all'
  dd_resume: number
  max_name_exposure: number | null
  /** the same cap summed over the entry's sector (security_master sector, else SEC SIC, else its own) */
  max_sector_exposure: number | null
  /** close once P&L falls this share of the entry premium below its best since entry */
  trailing_stop_pct: number | null
  interest_on_cash: boolean
  /** option P&L: stays in the account | swept to a money market | money market that funds extra contracts */
  premium: PremiumMode
  /** Black-Scholes rate: Treasury curve at each option's expiry | 1M bill for all */
  rate_match: RateMatch
  /** covered call only: strike >= cost basis x (1 + this); null = off */
  min_strike_vs_basis: number | null
  basis_mode: BasisMode
  below_basis: BelowBasis
  called_away: CalledAway
  /** covered call: 'all' = every holding (weight > 0), or a list of holdings; each gets its own chain and delta pick */
  cc_underlyings: 'all' | string[]
  /** covered call: buy each holding up to its next round lot from free cash on entry dates; rebalances keep the lots */
  cc_round_lots: boolean
  /** covered call: sell a new call the session called-away shares are bought back (not with called_away 'cash') */
  cc_reenter_after_rebuy: boolean
  /** short put, portfolio mode: 'none' = puts on ticker; 'all' or a list of holdings = a put book per holding */
  put_underlyings: 'none' | 'all' | string[]
  /** short put ITM at expiry: settle at intrinsic ('cash') or take the shares into the holding ('hold') */
  put_assigned: PutAssigned
  /** with put_underlyings: false = start in cash, stock only from assignment, never rebalanced */
  put_buy_holdings: boolean
  /** bp_pct over several underlyings: full each ('none'), bp_pct / N ('equal'), by holding weight ('weight') */
  bp_split: BpSplit
  /** rolling (credit structures): null = off; tested = close through a short strike or |delta| > roll_delta; dte = DTE <= roll_dte */
  roll_on: RollOn | null
  roll_delta: number | null
  roll_dte: number
  /** the new position's DTE target/window pushed out by this many days */
  roll_out_dte: number
  /** roll only when the new premium >= the buy-back cost */
  roll_for_credit: boolean
  /** a roll that can't happen: keep the position ('hold') or close it */
  roll_fallback: 'hold' | 'close'
  max_rolls: number | null
  /** new position's contracts: as closed ('same') or the normal sizing on current equity ('resize') */
  roll_qty: 'same' | 'resize'
  /** JSON only (Config JSON dialog), not in the builder: docs/DEBUGGING.md §4r-§4u */
  vix_steps?: [number | null, number][] | null
  vix_tranche?: number | null
  after_loss?: Record<string, unknown> | null
  roll?: Record<string, unknown> | null
  pm_grid?: Record<string, unknown> | null
  /** Collar long put: |delta| at put_delta, or the OTM put priced closest to the call (zero cost) */
  collar_put_mode: 'delta' | 'zero_cost'
  /** Collar put ITM at expiry: settle at intrinsic (keep shares) | sell 100 shares per collar at the put strike */
  collar_put_exercise: 'cash' | 'sell_shares'
  /** Calendar spread: put or call legs */
  calendar_kind: 'put' | 'call'
  /** Calendar spread strike: nearest the close | put_delta / call_delta */
  calendar_strike: 'atm' | 'delta'
  /** Calendar spread long leg: expiry nearest this DTE, same strike */
  far_dte: number
  /** Put / Call ratio spread: short options (at the wing strike) per long one (put_delta / call_delta), 2-5 */
  ratio_shorts: number
  /** Long / Short box spread prices: modeled at Treasury + spread ('rate', default) or the legs' market closes */
  box_pricing?: 'rate' | 'closes'
  /** box_pricing 'rate': basis points over the Treasury rate (both sides) */
  box_rate_spread_bps?: number
  /** an option open over a split: become its successor ('roll', default) or keep the old contract ('stale') */
  split_handling: 'stale' | 'roll'
  /** IV / delta model: European Black-Scholes ('bs') or American CRR tree ('binomial') */
  pricing_model: 'bs' | 'binomial'
}

export type RollOn = 'tested' | 'dte' | 'both'
export type PutAssigned = 'cash' | 'hold'
export type BpSplit = 'none' | 'equal' | 'weight'

export type BasisMode = 'cost' | 'net_premium'
export type BelowBasis = 'next_strike' | 'skip'
export type CalledAway = 'rebuy' | 'rebuy_margin' | 'cash'
export type PremiumMode = 'reinvest' | 'money_market' | 'pool'
export type RateMatch = 'expiry' | 'short'
export type DividendMode = 'reinvest' | 'cash' | 'money_market'

export type ConfigKey = keyof Config
export type EventKind = 'FOMC' | 'CPI' | 'NFP'
export type EventWindow = 'before_expiry' | number

export interface IndexTicker {
  name: string
  options_start: string
  note: string
  roots: string[]
}

export interface RegimeMeta {
  event_kinds: EventKind[]
  event_windows: string[]
  vix_buckets: string[]
  units: Record<string, string>
  data: Record<string, string>
}

export interface RegimeSnapshot {
  date: string
  vix: number | null
  vix3m: number | null
  vix_term: number | null
  contango: boolean | null
  vix_pct: number | null
  vvix: number | null
  spx_drawdown: number | null
  spx_rv20: number | null
  iv_rank: number | null
  iv_pct: number | null
  iv30: number | null
  events: Record<EventKind, { date: string; sessions: number; days: number } | null>
  expiration_used: string | null
  expiration_approx: boolean
  blocks: { field: 'vix' | 'contango' | 'vix_pct' | 'iv_rank' | 'events'; reason: string }[]
}

export interface RegimeRow {
  bucket: string
  trades: number
  win_rate: number | null
  pnl: number
  avg_pnl: number | null
  pnl_share: number | null
}

export interface RegimeBreakdown {
  run_id: string
  total: { trades: number; pnl: number; win_rate: number | null }
  regime_through: string | null
  dimensions: { vix?: RegimeRow[]; term?: RegimeRow[]; event?: RegimeRow[] }
}

export interface LegSpec {
  kind: 'P' | 'C'
  /** contracts per unit, signed: -1 short, +1 long; a ratio spread's short leg is -ratio_shorts */
  side: number
  /** a call's wing is above its main strike, a put's below; a box spread's call main is K1 and its put main K2 */
  role: 'main' | 'wing' | 'far'
}

export interface Structure {
  /** e.g. 'Short put', 'Iron condor', 'Long box spread' / 'Short box spread' (lend / borrow at the box rate) */
  name: string
  category: 'sell' | 'buy'
  description: string
  legs: LegSpec[]
  /** needs portfolio mode (Covered call): hidden in the options builder */
  portfolio_only?: boolean
}

export interface Preset {
  name: string
  description: string
  config: Config
}

export interface Meta {
  options_start: string
  defaults: Config
  structures: Structure[]
  presets: Preset[]
  entry_freqs: EntryFreq[]
  sweepable: Record<string, [number, number, number]>
  regime?: RegimeMeta
  /** option underlyings that are indexes (SPX): their own option start and a data note */
  index_tickers?: Record<string, IndexTicker>
  /** costs the builder sets when a box spread is picked (commission-only: $0.65/contract/leg, no fee, no slippage) */
  box_costs?: Partial<Config>
  /** absent on servers without portfolio mode */
  portfolio?: PortfolioMeta
  /** field metadata and builder layout (optlab/fieldmeta.py); absent on older servers */
  fields?: FieldMetaPayload
}

/* ----------------------------------------------------------------------------------------- portfolio */

export type Mode = 'options' | 'portfolio'
/** The top-level section: a backtest mode, or the Market dashboard (no backtest). */
export type AppMode = Mode | 'market'
export type Rebalance = 'none' | 'monthly' | 'quarterly' | 'yearly' | 'drift'

export interface Holding {
  symbol: string
  weight: number
}

export interface PortfolioConfig {
  holdings: Holding[]
  start: string
  end: string
  capital: number
  rebalance: Rebalance
  drift_pct: number
  leverage: number
  cost_bps: number
  margin_model: MarginModel
  pm_move: number
  interest_on_cash: boolean
  margin_spread: number
  margin_call: 'liquidate' | 'flag'
  benchmark: string
  dividends: DividendMode
  /** point-in-time universe instead of holdings (JSON only) */
  universe?: Record<string, unknown> | null
}

export type PfKey = keyof PortfolioConfig

export interface PortfolioPreset {
  name: string
  description: string
  portfolio: Partial<PortfolioConfig>
  options: Partial<Config> | null
}

export interface PortfolioMeta {
  defaults: PortfolioConfig
  presets: PortfolioPreset[]
}

export interface SymbolInfo {
  symbol: string
  name: string | null
  has_options: boolean
  first_price_date: string | null
  last_price_date: string | null
  delisted_on: string | null
}

export interface PfPreviewHolding {
  symbol: string
  name: string | null
  weight: number
  price: number | null
  shares: number
  value: number
}

export interface PfPreview {
  date: string
  capital: number
  holdings: PfPreviewHolding[]
  stock_value: number
  cash: number
  loan: number
  requirement: { stock_initial: number; stock_maintenance: number; options?: number }
  buying_power_excess: number
  overlay: Preview | null
  /** covered call: the holding the overlay card shows */
  overlay_symbol?: string
  /** covered call: one row per underlying */
  overlay_by_holding?: CcPreviewRow[]
  warnings: string[]
}

export interface CcPreviewRow {
  symbol: string
  shares: number
  lots: number
  contracts: number
  ok: boolean
  reason: string | null
  date: string
  spot: number | null
  contract: string | null
  strike: number | null
  delta: number | null
  iv: number | null
  credit: number | null
  premium: number
  expiration: string | null
  dte: number | null
}

/** One covered-call underlying's results (the last row is symbol 'TOTAL': additive fields summed, others null). */
export interface CcHolding {
  symbol: string
  contracts_sold: number
  positions: number
  premium: number
  options_pnl: number
  take_profits: number
  expired_worthless: number
  called_away: number
  shares_called_away: number
  dividends: number
  shares_start: number | null
  shares_end: number | null
  cost_basis_end: number | null
  net_basis_end: number | null
  open_contracts: number
  strikes_raised: number
  skipped_below_basis: number
  skipped_no_shares: number
  skipped_below_one_contract: number
  early_assignment_risk: number
  uncovered_days: number | null
  never_traded: string | null
  lot_topups?: number
  shares_bought_for_lots?: number
  cash_used_for_lots?: number
  lot_topups_unfunded?: number
  rebalances_held?: number
  rebuys_full?: number
  rebuys_partial?: number
  rebuy_pending_shares?: number
  reentries?: number
  reentries_skipped?: number
}

export interface PfRequest {
  portfolio: PortfolioConfig
  options: Config | null
}

export interface TickerInfo {
  ticker: string
  snapshot: number
  spot: number
  last_date: string
  first_price_date: string
  options_start: string
  kind?: 'index' | 'equity'
  note?: string | null
  loaded_at: string
}

export interface PreviewLeg {
  contract: string
  kind: 'P' | 'C'
  side: number
  role: string
  strike: number
  price: number
  delta: number
  iv: number
  volume: number
  /** box_pricing 'rate': the leg's market close (price is the modeled one) */
  close?: number
}

export interface PreviewOk {
  ok: true
  date: string
  expiration: string
  dte: number
  spot: number
  legs: PreviewLeg[]
  credit: number
  max_profit: number | null
  max_loss: number | null
  breakevens: number[]
  pop: number | null
  margin_per_contract: number | null
  contracts_at_start: number
  regime?: RegimeSnapshot | null
  payoff: { spot: number[]; expiry: number[]; today: number[] }
  /** box spreads: "Priced at Treasury + N bps (modeled), not market closes…" or the market-closes caveat */
  pricing_note?: string | null
  /** box_pricing 'rate': the rate the legs were priced at (Treasury at the DTE + the spread) */
  r_box?: number | null
}

export interface PreviewFail {
  ok: false
  date: string
  reason: string
  regime?: RegimeSnapshot | null
}

export type Preview = PreviewOk | PreviewFail

export type Stats = Record<string, number | null | undefined>

export interface Trade {
  id: number
  /** the underlying (covered calls on several holdings) */
  symbol?: string
  /** covered call: 'scheduled' or 're-entry' (sold the day the shares were bought back) */
  entry_reason?: string
  entry_date: string
  exit_date: string | null
  expiration: string
  legs: string
  contracts: string
  qty: number
  dte: number
  entry_S: number
  exit_S: number | null
  delta: number | null
  iv: number | null
  entry_premium: number
  exit_cost: number | null
  pnl: number
  pnl_pct_premium: number | null
  return_on_margin: number | null
  fees: number
  margin_at_entry: number
  days_held: number
  exit_reason: string
  stale_exit_price: boolean
  [k: string]: unknown
}

/** Fields every run has, whatever its kind. */
export interface BaseRun {
  id: string
  label: string
  created_at: string
  seconds: number
  lake_snapshot: number
  stats: Stats
  series: {
    date: string[]
    equity: number[]
    benchmark: (number | null)[]
    drawdown: number[]
    bench_drawdown: (number | null)[]
    bp_util: number[]
    margin: number[]
    open: number[]
    spot: number[]
  }
  monthly: { year: number; month: number; ret: number | null }[]
  yearly: { year: number; ret: number | null; bench: number | null }[]
  trades: Trade[]
  exit_reasons: { reason: string; count: number; pnl: number }[]
  event_summary: { type: string; detail: string; count: number }[]
  events: { date: string; type: string; detail: string }[]
  data_quality: Record<string, number | string | null>
  rules: { rule: string; setting: string }[]
  /** run warnings (e.g. no position opened: the guard rail that skipped every entry) */
  warnings?: string[]
  /** data-coverage warnings (optlab/coverage.py): sessions without option data, gaps, match rate, source caveats */
  data_warnings?: DataWarning[]
}

export interface DataWarning {
  kind: 'coverage' | 'gap' | 'match' | 'source' | 'error'
  source: string
  message: string
  [k: string]: unknown
}

export interface Run extends BaseRun {
  kind?: 'options'
  config: Config
}

export interface RebalanceRow {
  date: string
  symbol: string
  shares_delta: number
  price: number
  value: number
  cost: number
  reason: string
}

export interface PfRun extends BaseRun {
  kind: 'portfolio'
  config: PfRequest
  series: BaseRun['series'] & {
    stock_value: number[]
    options_value: number[]
    cash: number[]
    loan: number[]
    gross_leverage: number[]
    interest_cum: number[]
    options_pnl_cum: number[]
  }
  holdings_series: { date: string[]; weights: Record<string, (number | null)[]> }
  attribution: {
    equity_sleeve: number
    dividends?: number
    options: number
    interest: number
    money_market_interest?: number
    stock_costs: number
    option_fees: number
  }
  rebalances: RebalanceRow[]
  cc_holdings?: CcHolding[]
}

export type AnyRun = Run | PfRun

export interface RunSummary {
  id: string
  label: string
  created_at: string
  kind?: 'options' | 'portfolio'
  holdings?: string
  /** null for a portfolio run without an overlay */
  ticker: string | null
  structure: string | null
  start: string
  end: string
  total_return: number | null
  cagr: number | null
  max_drawdown: number | null
  /** Sharpe at rf = 0 (kept for old runs) */
  sharpe: number | null
  /** Sharpe net of the mean 1M T-bill over the run; absent on runs saved before 2026-12-05 */
  sharpe_excess?: number | null
  /** P&L of the option positions alone (no cash interest); absent on older runs */
  options_pnl?: number | null
  trades: number | null
  /** 'assistant' for the variant runs an improve job saved */
  origin?: 'ui' | 'assistant'
  improve_set?: string | null
}

export interface SweepRow {
  value: number
  total_return: number | null
  cagr: number | null
  max_drawdown: number | null
  sharpe: number | null
  sharpe_excess?: number | null
  win_rate: number | null
  trades: number | null
  max_bp_util: number | null
  options_pnl?: number | null
  max_gross_leverage?: number | null
}

export interface SweepResult {
  param: string
  rows: SweepRow[]
}

/* ------------------------------------------------------------------------------------- market (GET /api/market) */

export interface MarketReturns {
  grp: string
  symbol: string
  name: string
  date: string
  last: number
  r1d: number | null
  r1w: number | null
  r1m: number | null
  r3m: number | null
  ytd: number | null
  r1y: number | null
  vs_sma50: number | null
  vs_sma200: number | null
  dd_52w: number | null
  rv20: number | null
  spark: number[]
}

export interface MarketVolStat {
  metric: string
  date: string
  last: number
  pct_1y: number
  min_1y: number
  med_1y: number
  max_1y: number
  n: number
}

export interface MarketHistory {
  date: string[]
  spx: (number | null)[]
  ndx: (number | null)[]
  rut: (number | null)[]
  spx_sma50: (number | null)[]
  spx_sma200: (number | null)[]
  spx_dd52: (number | null)[]
  vix: (number | null)[]
  vix9d: (number | null)[]
  vix3m: (number | null)[]
  vvix: (number | null)[]
  skew: (number | null)[]
  vix_term: (number | null)[]
  vix_pct: (number | null)[]
  vvix_vix: (number | null)[]
  rv20: (number | null)[]
  vrp20: (number | null)[]
  r_3m: (number | null)[]
  r_2y: (number | null)[]
  r_10y: (number | null)[]
  slope_10y_2y: (number | null)[]
  slope_10y_3m: (number | null)[]
}

export interface MarketBreadthDay {
  date: string
  n: number
  median: number
  share_hi: number
  share_lo: number
  median_iv30: number
}

export interface MarketMover {
  side: 'up' | 'down'
  ticker: string
  iv30: number
  rank: number
  d_rank: number
  d_iv30: number
  d_spot: number
}

export interface MarketData {
  as_of: string
  state: { headline: string; detail: string; tone: 'pos' | 'warn' | 'neg'; trend: string; vol: string; curve: string | null }
  snapshot: number
  built_at: string
  seconds: number
  query_seconds: Record<string, number>
  history: MarketHistory
  backwardation: { start: string; end: string; sessions: number; peak: number }[]
  indexes: MarketReturns[]
  etfs: MarketReturns[]
  vol: {
    stats: Record<string, MarketVolStat>
    term: { label: string; date: string; vix9d: number | null; vix: number; vix3m: number | null; vix_term: number | null }[]
  }
  rates: { curve: { label: string; date: string; tenors: string[]; rates: number[] }[] }
  breadth: {
    min_obs: number
    history: { [K in keyof MarketBreadthDay]: MarketBreadthDay[K][] }
    today: MarketBreadthDay | null
    histogram: { bin: number; n: number }[]
    movers: MarketMover[]
    key: { ticker: string; date: string; iv30: number; rank: number | null; pct: number | null; d_iv30_1w: number | null }[]
  }
  events: { date: string; kind: string; time_et: string | null; detail: string | null; sessions: number; days: number }[]
}
