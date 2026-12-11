import { req } from '../api'
import type { Config, Mode, PfRequest } from '../types'

/** A saved strategy (GET/POST/PUT/DELETE /api/strategies, webapp/API.md "Saved strategies"). */
export interface Strategy {
  id: string
  name: string
  description: string
  kind: Mode
  /** options: a full Config; portfolio: {portfolio, options} */
  config: Config | PfRequest
  source_run: string | null
  created_at: string
  updated_at: string
}

export interface NewStrategy {
  name: string
  description?: string
  kind: Mode
  config: Config | PfRequest
  source_run?: string | null
}

const u = (id: string) => `/api/strategies/${encodeURIComponent(id)}`

export const strategiesApi = {
  list: () => req<Strategy[]>('GET', '/api/strategies'),
  create: (body: NewStrategy) => req<Strategy>('POST', '/api/strategies', body),
  update: (id: string, patch: { name?: string; description?: string; config?: Config | PfRequest }) =>
    req<Strategy>('PUT', u(id), patch),
  remove: (id: string) => req<{ ok: boolean }>('DELETE', u(id)),
}
