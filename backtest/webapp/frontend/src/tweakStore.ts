/**
 * The tweak loop and saved strategies (kept out of store.ts).
 *
 * Baseline: a pinned run per mode, else the last completed run. The diff chips compare the builder with the
 * baseline for the *next* run (pinned ?? the displayed run); the result deltas compare the displayed run with the
 * baseline it ran against (pinned, else the run that was on screen when it was started, kept in `prevOf`).
 */
import { useEffect } from 'react'
import { create } from 'zustand'
import { api } from './api'
import { useStore } from './store'
import { strategiesApi, type NewStrategy, type Strategy } from './lib/strategiesApi'
import { isPf, pfRequest } from './lib/portfolio'
import type { AnyRun, Mode } from './types'

const LS = { pinned: 'optlab.tweak.pinned', prevOf: 'optlab.tweak.prevOf', from: 'optlab.tweak.from' }
const MAX_PREV = 300

function lsGet<T>(k: string): T | null {
  try {
    const v = localStorage.getItem(k)
    return v ? (JSON.parse(v) as T) : null
  } catch {
    return null
  }
}
function lsSet(k: string, v: unknown) {
  try {
    localStorage.setItem(k, JSON.stringify(v))
  } catch {
    /* storage unavailable */
  }
}

export interface StartedFrom {
  type: 'preset' | 'strategy' | 'run'
  id: string
  name: string
}

export interface SweepSeed {
  mode: Mode
  param: string
  range: [number, number, number]
}

interface TweakState {
  pinned: Record<Mode, string | null>
  prevOf: Record<string, string>
  /** full runs fetched for baselines, by id */
  cache: Record<string, AnyRun>
  missing: Record<string, true>
  compareIds: string[] | null
  sweepSeed: SweepSeed | null
  startedFrom: Record<Mode, StartedFrom | null>

  strategies: Strategy[]
  strategiesLoaded: boolean
  strategiesError: string | null

  pin: (mode: Mode, id: string) => void
  unpin: (mode: Mode) => void
  ensureRun: (id: string) => Promise<AnyRun | null>
  openCompare: (ids: string[]) => void
  clearCompare: () => void
  /** Run a sweep of `param` over `values` on `base` and show it in the results' Sweep tab. */
  sweep: (mode: Mode, param: string, range: [number, number, number], values: number[], useDraft: boolean) => Promise<void>
  setStartedFrom: (mode: Mode, f: StartedFrom | null) => void

  fetchStrategies: () => Promise<void>
  createStrategy: (s: NewStrategy) => Promise<Strategy>
  updateStrategy: (id: string, patch: Parameters<typeof strategiesApi.update>[1]) => Promise<Strategy>
  deleteStrategy: (id: string) => Promise<void>
}

export const useTweak = create<TweakState>((set, get) => ({
  pinned: { options: null, portfolio: null, ...(lsGet<Record<Mode, string | null>>(LS.pinned) ?? {}) },
  prevOf: lsGet<Record<string, string>>(LS.prevOf) ?? {},
  cache: {},
  missing: {},
  compareIds: null,
  sweepSeed: null,
  startedFrom: { options: null, portfolio: null, ...(lsGet<Record<Mode, StartedFrom | null>>(LS.from) ?? {}) },

  strategies: [],
  strategiesLoaded: false,
  strategiesError: null,

  pin: (mode, id) => {
    const pinned = { ...get().pinned, [mode]: id }
    lsSet(LS.pinned, pinned)
    set({ pinned })
    void get().ensureRun(id)
  },

  unpin: (mode) => {
    const pinned = { ...get().pinned, [mode]: null }
    lsSet(LS.pinned, pinned)
    set({ pinned })
  },

  ensureRun: async (id) => {
    const s = useStore.getState()
    const live = [s.run, s.pfRun].find((r) => r?.id === id)
    if (live) return live
    const hit = get().cache[id]
    if (hit) return hit
    if (get().missing[id]) return null
    try {
      const r = await api.run(id)
      set({ cache: { ...get().cache, [id]: r } })
      return r
    } catch {
      set({ missing: { ...get().missing, [id]: true } })
      // a deleted pinned run stops being the baseline
      const p = get().pinned
      for (const m of ['options', 'portfolio'] as Mode[]) if (p[m] === id) get().unpin(m)
      return null
    }
  },

  openCompare: (ids) => {
    set({ compareIds: ids })
    useStore.getState().setDrawer(true)
  },
  clearCompare: () => set({ compareIds: null }),

  sweep: async (mode, param, range, values, useDraft) => {
    set({ sweepSeed: { mode, param, range } })
    const st = useStore.getState()
    if (mode === 'options') {
      const base = useDraft ? st.config : st.run?.config ?? st.config
      if (!base) return
      st.setTab('sweep')
      useStore.setState({ sweepRunning: true, sweepError: null, sweep: null })
      try {
        const sweep = await api.sweep(base, param, values)
        useStore.setState({ sweep, sweepRunning: false, sweepForRun: useStore.getState().run?.id ?? null })
      } catch (e) {
        useStore.setState({ sweepRunning: false, sweepError: (e as Error).message })
      }
      return
    }
    const { pf, overlay, overlayOn, pfRun } = st
    const base = useDraft || !pfRun ? (pf ? pfRequest(pf, overlay, overlayOn) : null) : pfRun.config
    if (!base) return
    st.setPfTab('sweep')
    useStore.setState({ pfSweepRunning: true, pfSweepError: null, pfSweep: null })
    try {
      const pfSweep = await api.pfSweep(base, param, values)
      useStore.setState({ pfSweep, pfSweepRunning: false })
    } catch (e) {
      useStore.setState({ pfSweepRunning: false, pfSweepError: (e as Error).message })
    }
  },

  setStartedFrom: (mode, f) => {
    const startedFrom = { ...get().startedFrom, [mode]: f }
    lsSet(LS.from, startedFrom)
    set({ startedFrom })
  },

  fetchStrategies: async () => {
    try {
      const strategies = await strategiesApi.list()
      set({ strategies, strategiesLoaded: true, strategiesError: null })
    } catch (e) {
      set({ strategiesLoaded: true, strategiesError: (e as Error).message })
    }
  },

  createStrategy: async (body) => {
    const s = await strategiesApi.create(body)
    set({ strategies: [s, ...get().strategies] })
    get().setStartedFrom(body.kind, { type: 'strategy', id: s.id, name: s.name })
    return s
  },

  updateStrategy: async (id, patch) => {
    const s = await strategiesApi.update(id, patch)
    set({ strategies: [s, ...get().strategies.filter((x) => x.id !== id)] })
    const from = get().startedFrom[s.kind]
    if (from?.type === 'strategy' && from.id === id) get().setStartedFrom(s.kind, { ...from, name: s.name })
    return s
  },

  deleteStrategy: async (id) => {
    await strategiesApi.remove(id)
    set({ strategies: get().strategies.filter((x) => x.id !== id) })
    for (const m of ['options', 'portfolio'] as Mode[]) {
      const f = get().startedFrom[m]
      if (f?.type === 'strategy' && f.id === id) get().setStartedFrom(m, null)
    }
  },
}))

/** Remember which run each new run ran against, and keep the run it replaced on screen in the cache. */
function onRunLanded(mode: Mode, next: AnyRun, prev: AnyRun | null) {
  const t = useTweak.getState()
  const base = t.pinned[mode] ?? (prev && prev.id !== next.id ? prev.id : null)
  const cache = prev ? { ...t.cache, [prev.id]: prev } : t.cache
  if (!base) {
    useTweak.setState({ cache })
    return
  }
  let prevOf = { ...t.prevOf, [next.id]: base }
  const keys = Object.keys(prevOf)
  if (keys.length > MAX_PREV) prevOf = Object.fromEntries(keys.slice(keys.length - MAX_PREV).map((k) => [k, prevOf[k]]))
  lsSet(LS.prevOf, prevOf)
  useTweak.setState({ prevOf, cache })
}

useStore.subscribe((s, p) => {
  if (s.run && s.run !== p.run && p.running && !s.running && !isPf(s.run)) onRunLanded('options', s.run, p.run)
  if (s.pfRun && s.pfRun !== p.pfRun && p.pfRunning && !s.pfRunning) onRunLanded('portfolio', s.pfRun, p.pfRun)
  // a deleted run that was the baseline stops being one
  if (s.runs !== p.runs && p.runs.length > s.runs.length) {
    const gone = p.runs.filter((r) => !s.runs.some((x) => x.id === r.id)).map((r) => r.id)
    const t = useTweak.getState()
    for (const m of ['options', 'portfolio'] as Mode[]) if (t.pinned[m] && gone.includes(t.pinned[m]!)) t.unpin(m)
  }
})

/** The run the next run will be compared with: the pinned one, else the run on screen. */
export function useNextBaselineId(mode: Mode): string | null {
  const pinned = useTweak((s) => s.pinned[mode])
  const shown = useStore((s) => (mode === 'portfolio' ? s.pfRun?.id : s.run?.id))
  return pinned ?? shown ?? null
}

/** The run the displayed run is compared with (null = none). */
export function useRunBaselineId(mode: Mode, runId: string | null | undefined): string | null {
  const pinned = useTweak((s) => s.pinned[mode])
  const prev = useTweak((s) => (runId ? s.prevOf[runId] : undefined))
  if (!runId) return null
  if (pinned && pinned !== runId) return pinned
  return prev && prev !== runId ? prev : null
}

/** A run by id for display (the live one, the cache, or fetched once); null while loading or when gone. */
export function useRunById(id: string | null): AnyRun | null {
  const live = useStore((s) => (id && s.run?.id === id ? s.run : id && s.pfRun?.id === id ? s.pfRun : null))
  const cached = useTweak((s) => (id ? s.cache[id] ?? null : null))
  const ensure = useTweak((s) => s.ensureRun)
  useEffect(() => {
    if (id && !live && !cached) void ensure(id)
  }, [id, live, cached, ensure])
  return live ?? cached
}
