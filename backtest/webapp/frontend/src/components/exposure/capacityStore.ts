import { create } from 'zustand'
import { exposureApi, type CapacityPlan, type CapacityRow } from './exposureApi'

/* Capacity curves per run: the points stream in one sweep request at a time, so the curve fills as it runs, a stop
   takes effect between points (the point in flight is aborted client-side; the server finishes it and drops the
   answer), and switching tabs does not lose a curve in progress. */

export interface Curve {
  plan: CapacityPlan
  rows: CapacityRow[]
  running: boolean
  done: number
  started: number
  finished: number | null
  error: string | null
  stopped: boolean
}

interface S {
  curves: Record<string, Curve>
  start: (runId: string, plan: CapacityPlan) => Promise<void>
  stop: (runId: string) => void
  clear: (runId: string) => void
}

const ctrls: Record<string, AbortController> = {}

export const useCapacity = create<S>((set, get) => ({
  curves: {},

  start: async (runId, plan) => {
    if (get().curves[runId]?.running) return
    const ctrl = new AbortController()
    ctrls[runId] = ctrl
    const put = (p: Partial<Curve>) =>
      set((s) => ({ curves: { ...s.curves, [runId]: { ...(s.curves[runId] as Curve), ...p } } }))
    set((s) => ({
      curves: {
        ...s.curves,
        [runId]: { plan, rows: [], running: true, done: 0, started: Date.now(), finished: null, error: null, stopped: false },
      },
    }))
    for (const cap of plan.points) {
      if (ctrl.signal.aborted) break
      const t0 = performance.now()
      try {
        const r = await exposureApi.sweepPoint(plan, cap, ctrl.signal)
        const row = { ...r.rows[0], seconds: (performance.now() - t0) / 1000 }
        const cur = get().curves[runId]
        put({ rows: [...(cur?.rows ?? []), row], done: (cur?.done ?? 0) + 1 })
      } catch (e) {
        if ((e as Error).name === 'AbortError') break
        put({ error: `${(e as Error).message} (at ${cap.toLocaleString('en-US')})` })
        break
      }
    }
    put({ running: false, finished: Date.now(), stopped: ctrl.signal.aborted })
    delete ctrls[runId]
  },

  stop: (runId) => {
    ctrls[runId]?.abort()
  },

  clear: (runId) => {
    ctrls[runId]?.abort()
    set((s) => {
      const c = { ...s.curves }
      delete c[runId]
      return { curves: c }
    })
  },
}))
