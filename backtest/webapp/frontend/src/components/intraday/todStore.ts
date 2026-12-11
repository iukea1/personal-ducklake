import { create } from 'zustand'
import { api, ApiError } from '../../api'
import type { BaseRun, PfRun, Run, SweepRow } from '../../types'
import { hhmmToMin, runKind } from './api'

/* Time-of-day grid state per run: an entry_time x exit_time grid in minute mode, run row by row through the normal
   sweep endpoints (POST /api/sweep, /api/portfolio/sweep with param exit_time / options.exit_time in ET minutes). */

export type TodRow = SweepRow & {
  final_equity?: number | null
  minute_fill_coverage?: number | null
  minute_fills?: number | null
  minute_fallbacks?: number | null
  minute_entry_edge?: number | null
  minute_exit_edge?: number | null
  minute_fill_edge?: number | null
  minute_trigger_exits?: number | null
}

export type TodSetup = { entries: string[]; exits: string[]; start: string; end: string; triggers: boolean }

export type TodGrid = TodSetup & {
  cells: Record<string, TodRow>
  ref: TodRow | null
  status: 'running' | 'done' | 'cancelled' | 'error'
  error: string | null
  done: number
  total: number
  startedAt: number
  secs: number | null
}

export const cellKey = (entry: string, exit: string) => `${entry}|${exit}`

type S = {
  grids: Record<string, TodGrid>
  stop: Record<string, boolean>
  run: (run: BaseRun, setup: TodSetup) => Promise<void>
  cancel: (runId: string) => void
  clear: (runId: string) => void
}

export const useTod = create<S>((set, get) => ({
  grids: {},
  stop: {},
  cancel: (id) => set((s) => ({ stop: { ...s.stop, [id]: true } })),
  clear: (id) =>
    set((s) => {
      const g = { ...s.grids }
      delete g[id]
      return { grids: g }
    }),
  run: async (run, setup) => {
    const id = run.id
    const patch = (p: Partial<TodGrid>) => set((s) => ({ grids: { ...s.grids, [id]: { ...s.grids[id], ...p } } }))
    set((s) => ({
      stop: { ...s.stop, [id]: false },
      grids: {
        ...s.grids,
        [id]: { ...setup, cells: {}, ref: null, status: 'running', error: null, done: 0, total: setup.entries.length * setup.exits.length + 1, startedAt: Date.now(), secs: null },
      },
    }))
    const values = setup.exits.map(hhmmToMin)
    const kind = runKind(run)
    const minuteOpts = (o: Record<string, unknown>, entry: string) => ({
      ...o,
      fill_resolution: 'minute',
      entry_time: entry,
      intraday_triggers: setup.triggers,
    })
    try {
      // the daily-close reference over the same range: one daily-mode run (entry_time is ignored in daily mode)
      const daily = { fill_resolution: 'daily', intraday_triggers: false }
      if (kind === 'options') {
        const c = (run as Run).config
        const r = await api.sweep({ ...c, start: setup.start, end: setup.end, ...daily } as never, 'entry_time', [values[0] ?? 600])
        patch({ ref: r.rows[0] as TodRow, done: 1 })
      } else {
        const c = (run as PfRun).config
        const r = await api.pfSweep(
          { portfolio: { ...c.portfolio, start: setup.start, end: setup.end }, options: { ...(c.options as object), ...daily } as never },
          'options.entry_time',
          [values[0] ?? 600],
        )
        patch({ ref: r.rows[0] as TodRow, done: 1 })
      }
      for (const entry of setup.entries) {
        if (get().stop[id]) {
          patch({ status: 'cancelled', secs: (Date.now() - get().grids[id].startedAt) / 1000 })
          return
        }
        let rows: TodRow[]
        if (kind === 'options') {
          const c = (run as Run).config
          rows = (await api.sweep({ ...minuteOpts(c as never, entry), start: setup.start, end: setup.end } as never, 'exit_time', values)).rows as TodRow[]
        } else {
          const c = (run as PfRun).config
          rows = (
            await api.pfSweep(
              { portfolio: { ...c.portfolio, start: setup.start, end: setup.end }, options: minuteOpts(c.options as never, entry) as never },
              'options.exit_time',
              values,
            )
          ).rows as TodRow[]
        }
        const g = get().grids[id]
        const cells = { ...g.cells }
        rows.forEach((r, i) => (cells[cellKey(entry, setup.exits[i])] = r))
        patch({ cells, done: g.done + rows.length })
      }
      patch({ status: 'done', secs: (Date.now() - get().grids[id].startedAt) / 1000 })
    } catch (e) {
      patch({ status: 'error', error: e instanceof ApiError ? e.message : String(e), secs: (Date.now() - get().grids[id].startedAt) / 1000 })
    }
  },
}))
