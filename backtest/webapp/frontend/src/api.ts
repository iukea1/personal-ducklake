import type {
  AnyRun, Config, MarketData, Meta, PfPreview, PfRequest, PfRun, Preview, RegimeBreakdown, Run, RunSummary, SweepResult, SymbolInfo,
  TickerInfo,
} from './types'
import { installFieldMeta } from './lib/fields'
import './lib/portfolio'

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
    const msg =
      typeof d === 'string'
        ? d
        : Array.isArray(d)
          ? d.map((x) => (typeof x === 'string' ? x : (x as { msg?: string }).msg ?? JSON.stringify(x))).join('; ')
          : `${res.status} ${res.statusText}`
    throw new ApiError(res.status, msg)
  }
  return data as T
}

export const api = {
  /** Also installs the field metadata (lib/fields.ts) before anything renders from it. */
  meta: () =>
    req<Meta>('GET', '/api/meta').then((m) => {
      installFieldMeta(m)
      return m
    }),
  ticker: (sym: string) => req<TickerInfo>('GET', `/api/ticker/${encodeURIComponent(sym)}`),
  refresh: (sym: string) => req<TickerInfo>('POST', `/api/ticker/${encodeURIComponent(sym)}/refresh`),
  preview: (config: Config, as_of: string | null, signal?: AbortSignal) =>
    req<Preview>('POST', '/api/preview', { config, as_of }, signal),
  backtest: (config: Config, label?: string) =>
    req<Run>('POST', '/api/backtest', { config, label: label || undefined }),
  sweep: (config: Config, param: string, values: number[]) =>
    req<SweepResult>('POST', '/api/sweep', { config, param, values }),
  runs: () => req<RunSummary[]>('GET', '/api/runs'),
  run: (id: string) => req<AnyRun>('GET', `/api/runs/${encodeURIComponent(id)}`),
  deleteRun: (id: string) => req<{ ok: boolean }>('DELETE', `/api/runs/${encodeURIComponent(id)}`),
  regimes: (id: string, signal?: AbortSignal) =>
    req<RegimeBreakdown>('GET', `/api/runs/${encodeURIComponent(id)}/regimes`, undefined, signal),
  tradesCsvUrl: (id: string) => `/api/runs/${encodeURIComponent(id)}/trades.csv`,
  rebalancesCsvUrl: (id: string) => `/api/runs/${encodeURIComponent(id)}/rebalances.csv`,
  tearsheetUrl: (id: string) => `/api/runs/${encodeURIComponent(id)}/tearsheet`,

  market: (refresh = false) => req<MarketData>('GET', `/api/market${refresh ? '?refresh=true' : ''}`),
  symbols: (q: string, limit = 12, signal?: AbortSignal) =>
    req<SymbolInfo[]>('GET', `/api/symbols?q=${encodeURIComponent(q)}&limit=${limit}`, undefined, signal),
  pfPreview: (body: PfRequest, as_of: string | null, signal?: AbortSignal) =>
    req<PfPreview>('POST', '/api/portfolio/preview', { ...body, as_of }, signal),
  pfBacktest: (body: PfRequest, label?: string) =>
    req<PfRun>('POST', '/api/portfolio/backtest', { ...body, label: label || undefined }),
  pfSweep: (body: PfRequest, param: string, values: number[]) =>
    req<SweepResult>('POST', '/api/portfolio/sweep', { ...body, param, values }),
}
