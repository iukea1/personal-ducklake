/* Per-tab Market data: GET /api/market/<tab>, fetched the first time a tab is opened and kept for the session.
   The server memoizes each tab for 15 min; the TopBar refresh button calls refreshMarket(current tab), which asks
   the server to rebuild (?refresh=true marks every server-side Market memo stale) and drops the other tabs' client
   copies, so each refetches fresh data when next opened. Tab files read their data with useMarketTab() (kit.tsx). */
import { create } from 'zustand'
import { req } from '../../api'

export const MARKET_TAB_IDS = ['today', 'overview', 'ideas', 'equities', 'breadth', 'volatility', 'options', 'events', 'sentiment'] as const
export type MarketTabId = (typeof MARKET_TAB_IDS)[number]

/** Fields every tab payload starts with (optlab/market.py meta()). */
export interface TabMeta {
  tab: MarketTabId
  as_of: string
  snapshot: number
  built_at: string
  seconds: number
  query_seconds: Record<string, number | Record<string, number>>
  /** per-panel freshness and study-verdict badges (optlab/market_panels.py meta()); read by <Panel pid> in kit.tsx */
  panels?: Record<string, PanelInfo>
}

/** One source of a panel: its newest data date and how it stands against the lake's freshness check. */
export interface PanelSource {
  source: string
  label: string
  data_date: string | null
  /** final sessions after data_date */
  behind: number | null
  last_final: string | null
  /** fresh: on schedule; lagging: older, but inside its freshness limit; stale: the lake's freshness check fails;
      static: closed vendor history, no check */
  status: 'fresh' | 'lagging' | 'stale' | 'static'
  cadence: string | null
  check: { table: string; newest: string | null; basis: 'sessions' | 'days'; max_lag: number | null } | null
}

/** The study that tested the panel as a signal: validated = act on it; context = no tradable edge; noise = tested,
    predicts nothing; none = no study (a description of the market). */
export interface PanelVerdict {
  status: 'validated' | 'context' | 'noise' | 'none'
  study: string | null
  study_url: string | null
  note: string
}

export interface PanelInfo {
  /** worst first */
  sources: PanelSource[]
  /** null: the panel's rows each name their own study (no chip) */
  verdict: PanelVerdict | null
}

interface Entry {
  data: unknown | null
  loading: boolean
  error: string | null
}

interface TabsState {
  tabs: Partial<Record<MarketTabId, Entry>>
  /** set by the Market shell; the TopBar refresh button acts on it */
  active: MarketTabId
  setActive: (t: MarketTabId) => void
  load: (t: MarketTabId, refresh?: boolean) => Promise<void>
  refresh: () => Promise<void>
}

export const useMarketTabs = create<TabsState>((set, get) => ({
  tabs: {},
  active: 'today',
  setActive: (active) => set({ active }),
  load: async (t, refresh = false) => {
    const cur = get().tabs[t]
    if (cur?.loading) return
    set((s) => ({ tabs: { ...s.tabs, [t]: { data: cur?.data ?? null, loading: true, error: null } } }))
    try {
      const data = await req<unknown>('GET', `/api/market/${t}${refresh ? '?refresh=true' : ''}`)
      set((s) => ({ tabs: { ...s.tabs, [t]: { data, loading: false, error: null } } }))
    } catch (e) {
      set((s) => ({ tabs: { ...s.tabs, [t]: { data: cur?.data ?? null, loading: false, error: (e as Error).message } } }))
    }
  },
  refresh: async () => {
    const t = get().active
    // other tabs: drop the client copy; the server rebuilds them on their next request (their memo is now stale)
    set((s) => ({ tabs: { [t]: s.tabs[t] } as TabsState['tabs'] }))
    await get().load(t, true)
  },
}))

/** The deep link of a tab: #/market/<id>. */
export function tabHref(id: MarketTabId) {
  return `#/market/${id}`
}
