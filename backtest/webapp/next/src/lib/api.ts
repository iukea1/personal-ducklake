import type {
  Bounds, Capacity, Compare, Context, Goal, JournalPage, Landing, Meta, OptPreview, PfPreview, Premortem, Regimes, Run,
  RunSummary, SymbolHit, TickerInfo,
} from './types'

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

export async function req<T>(method: string, url: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  let res: Response
  try {
    res = await fetch(url, {
      method,
      headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal,
    })
  } catch (e) {
    if ((e as Error).name === 'AbortError') throw e
    throw new ApiError(0, 'Cannot reach the Optlab server.')
  }
  const text = await res.text()
  let data: unknown = null
  try {
    data = text ? JSON.parse(text) : null
  } catch {
    data = null
  }
  if (!res.ok) {
    const d = (data as { detail?: unknown } | null)?.detail
    const msg = typeof d === 'string' ? d : `${res.status} ${res.statusText}`
    throw new ApiError(res.status, msg)
  }
  return data as T
}

const e = encodeURIComponent

export interface OptionsRequest {
  mode: 'options'
  config: Record<string, unknown>
}
export interface PortfolioRequest {
  mode: 'portfolio'
  portfolio: Record<string, unknown>
  options: Record<string, unknown> | null
}
export type PlanRequest = OptionsRequest | PortfolioRequest

export const api = {
  landing: () => req<Landing>('GET', '/api/next/landing'),
  goals: () => req<{ goals: Goal[] }>('GET', '/api/next/goals').then((r) => r.goals),
  runs: () => req<RunSummary[]>('GET', '/api/runs'),
  run: (id: string) => req<Run>('GET', `/api/runs/${e(id)}`),
  context: (id: string) => req<Context>('GET', `/api/next/runs/${e(id)}/context`),
  compare: (id: string) => req<Compare>('GET', `/api/next/runs/${e(id)}/compare`),
  regimes: (id: string) => req<Regimes>('GET', `/api/runs/${e(id)}/regimes`),
  capacity: (id: string) => req<Capacity>('GET', `/api/runs/${e(id)}/capacity`),
  journal: (id: string, pid: number) => req<JournalPage>('GET', `/api/runs/${e(id)}/journal?pid=${pid}&limit=1000`),
  ticker: (sym: string) => req<TickerInfo>('GET', `/api/ticker/${e(sym)}`),
  symbols: (q: string, signal?: AbortSignal) =>
    req<{ symbol: string; name: string | null; has_options: boolean | null; last_price_date: string | null }[]>(
      'GET', `/api/symbols?q=${e(q)}&limit=8`, undefined, signal),
  preview: (r: PlanRequest, signal?: AbortSignal) =>
    r.mode === 'options'
      ? req<OptPreview>('POST', '/api/preview', { config: r.config, as_of: null }, signal).then((p) => ({ kind: 'options' as const, p }))
      : req<PfPreview>('POST', '/api/portfolio/preview', { portfolio: r.portfolio, options: r.options, as_of: null }, signal)
          .then((p) => ({ kind: 'portfolio' as const, p })),
  backtest: (r: PlanRequest, label: string) =>
    r.mode === 'options'
      ? req<Run>('POST', '/api/backtest', { config: r.config, label })
      : req<Run>('POST', '/api/portfolio/backtest', { portfolio: r.portfolio, options: r.options, label }),
  meta: () => req<Meta>('GET', '/api/meta'),
  bounds: (symbols: string[]) => req<Bounds>('GET', `/api/next/bounds?symbols=${e(symbols.join(','))}`),
  search: (q: string, signal?: AbortSignal) =>
    req<SymbolHit[]>('GET', `/api/symbols?q=${e(q)}&limit=8&indexes=true`, undefined, signal),
  deleteRun: (id: string) => req<{ ok: boolean }>('DELETE', `/api/runs/${e(id)}`),
  /** The same backtest, cancellable (the advanced builder's time limit and Cancel button). */
  backtestAbortable: (r: PlanRequest, label: string, signal: AbortSignal) =>
    r.mode === 'options'
      ? req<Run>('POST', '/api/backtest', { config: r.config, label }, signal)
      : req<Run>('POST', '/api/portfolio/backtest', { portfolio: r.portfolio, options: r.options, label }, signal),
  premortem: (body: { ticker: string; start: string; end?: string; horizon_days: number; checks: { id: string; side: 'down' | 'up'; move: number }[] }, signal?: AbortSignal) =>
    req<Premortem>('POST', '/api/next/premortem', body, signal),
}

/** Load once per key; components share the promise. */
const cache = new Map<string, Promise<unknown>>()
export function cached<T>(key: string, fn: () => Promise<T>): Promise<T> {
  let p = cache.get(key) as Promise<T> | undefined
  if (!p) {
    p = fn()
    p.catch(() => cache.delete(key))
    cache.set(key, p)
  }
  return p
}
export function dropCache(prefix: string) {
  for (const k of cache.keys()) if (k.startsWith(prefix)) cache.delete(k)
}
