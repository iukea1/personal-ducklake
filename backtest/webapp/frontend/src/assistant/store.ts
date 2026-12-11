import { create } from 'zustand'
import { api, ApiError } from '../api'
import { useStore } from '../store'
import { isPf } from '../lib/portfolio'
import type { Mode } from '../types'
import { assistantApi, improveUrl, postSSE } from './api'
import type { AssistantStatus, DraftResponse, ImproveResult, ImproveStatus, Usage, Variant } from './types'

/** The backtest mode a draft targets: the active one, or options when the Market section is open. */
function backtestMode(): Mode {
  const m = useStore.getState().mode
  return m === 'market' ? 'options' : m
}

const SETS_KEY = 'optlab.improveSets'

function loadSets(): Record<string, string> {
  try {
    return (JSON.parse(localStorage.getItem(SETS_KEY) ?? '{}') as Record<string, string>) ?? {}
  } catch {
    return {}
  }
}
function saveSets(s: Record<string, string>) {
  try {
    localStorage.setItem(SETS_KEY, JSON.stringify(s))
  } catch {
    /* storage unavailable */
  }
}

export type View = 'describe' | 'improve'
type Phase = 'idle' | 'running' | 'done' | 'error'

export interface ImproveState {
  runId: string
  runLabel: string
  kind: Mode
  phase: Phase
  ideas: boolean
  status: ImproveStatus | null
  variants: Variant[]
  result: ImproveResult | null
  usage: Usage | null
  error: string | null
  loading: boolean
  explain: { text: string; usage?: Usage | null; cached?: boolean } | null
  explaining: boolean
  explainError: string | null
}

interface AState {
  open: boolean
  view: View
  status: AssistantStatus | null
  statusError: string | null
  /** set when an LLM call came back 429: the daily token cap */
  capHit: boolean

  /* describe */
  text: string
  dMode: Mode
  busy: boolean
  dError: string | null
  draft: DraftResponse | null
  manual: boolean
  picks: Record<string, unknown>
  answered: Record<string, unknown>
  parseUsage: Usage | null

  /* improve */
  imp: ImproveState | null
  sets: Record<string, string>
  abort: AbortController | null

  openDescribe: () => void
  close: () => void
  refreshStatus: () => Promise<void>
  setText: (t: string) => void
  setDMode: (m: Mode) => void
  parse: () => Promise<void>
  startManual: () => Promise<void>
  pick: (field: string, value: unknown) => void
  submitAnswers: () => Promise<void>
  resetDescribe: () => void
  applyDraft: (run: boolean) => Promise<void>

  openImprove: (runId: string, kind: Mode, label: string) => void
  openImproveSet: (runId: string) => void
  /** open a stored set by its id (e.g. from an "AI: …" variant run in the runs drawer) */
  openSetById: (setId: string) => void
  setIdeas: (on: boolean) => void
  startImprove: () => Promise<void>
  stopImprove: () => void
  explain: () => Promise<void>
  openVariantRun: (runId: string) => Promise<void>
  applyVariant: (runId: string) => Promise<void>
}

function freshImprove(runId: string, kind: Mode, label: string, ideas: boolean): ImproveState {
  return {
    runId,
    runLabel: label,
    kind,
    phase: 'idle',
    ideas,
    status: null,
    variants: [],
    result: null,
    usage: null,
    error: null,
    loading: false,
    explain: null,
    explaining: false,
    explainError: null,
  }
}

const isCap = (e: unknown) => e instanceof ApiError && e.status === 429

export const useAssistant = create<AState>((set, get) => {
  const patchImp = (p: Partial<ImproveState>) => {
    const imp = get().imp
    if (imp) set({ imp: { ...imp, ...p } })
  }
  const available = () => !!get().status?.available && !get().capHit

  return {
    open: false,
    view: 'describe',
    status: null,
    statusError: null,
    capHit: false,

    text: '',
    dMode: backtestMode(),
    busy: false,
    dError: null,
    draft: null,
    manual: false,
    picks: {},
    answered: {},
    parseUsage: null,

    imp: null,
    sets: loadSets(),
    abort: null,

    openDescribe: () => {
      const s = get()
      // a finished flow from earlier stays; an untouched one follows the app's mode
      set({ open: true, view: 'describe', ...(s.draft ? {} : { dMode: backtestMode() }) })
      void get().refreshStatus()
    },
    close: () => set({ open: false }),

    refreshStatus: async () => {
      try {
        const status = await assistantApi.status()
        const used = (status.usage_today?.input_tokens ?? 0) + (status.usage_today?.output_tokens ?? 0)
        const cap = dailyCap(status)
        set({ status, statusError: null, capHit: !!cap && used >= cap })
      } catch (e) {
        const msg =
          e instanceof ApiError && e.status === 404
            ? 'This Optlab server has no assistant endpoints yet. Restart it from the current code.'
            : (e as Error).message
        set({ status: { available: false, reason: msg }, statusError: msg })
      }
    },

    setText: (text) => set({ text: text.slice(0, 2000) }),
    setDMode: (dMode) => set({ dMode }),

    parse: async () => {
      const { text, dMode, busy } = get()
      if (busy || !text.trim() || !available()) return
      set({ busy: true, dError: null })
      try {
        const r = await assistantApi.parse(text.trim(), dMode)
        set({ draft: r, dMode: r.mode, manual: false, picks: defaultsOf(r), answered: {}, parseUsage: r.usage ?? null, busy: false })
      } catch (e) {
        set({ busy: false, dError: (e as Error).message, capHit: get().capHit || isCap(e) })
      }
      void get().refreshStatus()
    },

    startManual: async () => {
      const { dMode, busy } = get()
      if (busy) return
      set({ busy: true, dError: null })
      try {
        const r = await assistantApi.answer(dMode, { options: {}, portfolio: {} }, {}, [])
        set({ draft: r, dMode: r.mode ?? dMode, manual: true, picks: defaultsOf(r), answered: {}, parseUsage: null, busy: false })
      } catch (e) {
        set({ busy: false, dError: (e as Error).message })
      }
    },

    pick: (field, value) => set({ picks: { ...get().picks, [field]: value } }),

    submitAnswers: async () => {
      const { draft, picks, busy, answered } = get()
      if (!draft || busy) return
      const answers: Record<string, unknown> = {}
      for (const q of draft.questions) answers[q.field] = q.field in picks ? picks[q.field] : q.default
      set({ busy: true, dError: null })
      try {
        const r = await assistantApi.answer(draft.mode, draft.draft, answers, draft.filled ?? [])
        set({ draft: r, picks: defaultsOf(r), answered: { ...answered, ...answers }, busy: false })
      } catch (e) {
        set({ busy: false, dError: (e as Error).message })
      }
    },

    resetDescribe: () => set({ draft: null, manual: false, picks: {}, answered: {}, dError: null, parseUsage: null }),

    applyDraft: async (run) => {
      const d = get().draft
      if (!d) return
      const overlayOff = d.mode === 'portfolio' && d.draft.overlay === false
      await useStore.getState().applyDraft(d.mode, overlayOff ? null : d.draft.options, d.draft.portfolio)
      set({ open: false })
      if (run) void useStore.getState().runActive()
    },

    /* --------------------------------------------------------------------------------- improve */

    openImprove: (runId, kind, label) => {
      const cur = get().imp
      set({ open: true, view: 'improve' })
      void get().refreshStatus()
      if (cur && cur.runId === runId) return
      if (cur?.phase === 'running') {
        // one improve at a time: keep showing the running one
        return
      }
      set({ imp: freshImprove(runId, kind, label, true) })
      const setId = get().sets[runId]
      if (setId) void loadSet(setId)
    },

    openImproveSet: (runId) => {
      const s = useStore.getState()
      const r = s.runs.find((x) => x.id === runId)
      get().openImprove(runId, r?.kind === 'portfolio' ? 'portfolio' : 'options', r?.label ?? runId)
    },

    openSetById: (setId) => {
      const cur = get().imp
      set({ open: true, view: 'improve' })
      void get().refreshStatus()
      if (cur?.phase === 'running' || (cur?.result?.set_id === setId)) return
      set({ imp: { ...freshImprove('', 'options', 'Loading…', true), loading: true } })
      void loadSet(setId)
    },

    setIdeas: (ideas) => patchImp({ ideas }),

    startImprove: async () => {
      const imp = get().imp
      if (!imp || imp.phase === 'running') return
      const ac = new AbortController()
      const ideas = imp.ideas && available()
      set({
        abort: ac,
        imp: { ...freshImprove(imp.runId, imp.kind, imp.runLabel, ideas), phase: 'running', status: { text: 'Starting…', done: 0, total: 0 } },
      })
      try {
        await postSSE(
          improveUrl,
          { run_id: imp.runId, ideas },
          (ev, data) => {
            const cur = get().imp
            if (!cur || cur.runId !== imp.runId) return
            if (ev === 'status') {
              patchImp({ status: data as ImproveStatus })
              const sid = (data as { set_id?: string }).set_id
              // remember the set at once: the job keeps running server-side if this tab goes away
              if (sid && get().sets[imp.runId] !== sid) {
                const sets = { ...get().sets, [imp.runId]: sid }
                saveSets(sets)
                set({ sets })
              }
            }
            else if (ev === 'variant') patchImp({ variants: [...cur.variants, data as Variant] })
            else if (ev === 'result') {
              const result = data as ImproveResult
              patchImp({ result })
              const sets = { ...get().sets, [result.baseline_run_id ?? imp.runId]: result.set_id }
              saveSets(sets)
              set({ sets })
            } else if (ev === 'done') {
              patchImp({ usage: (data as { usage?: Usage })?.usage ?? null })
            } else if (ev === 'error') {
              const d = data as { detail?: string; text?: string } | string
              patchImp({ error: typeof d === 'string' ? d : d.detail ?? d.text ?? 'Improve failed' })
            }
          },
          ac.signal,
        )
        const cur = get().imp
        if (cur) patchImp({ phase: cur.result ? 'done' : 'error', error: cur.result ? cur.error : cur.error ?? 'The improve stream ended without a result.' })
      } catch (e) {
        if ((e as Error).name === 'AbortError') patchImp({ phase: 'idle', status: null })
        else patchImp({ phase: 'error', error: (e as Error).message })
      } finally {
        set({ abort: null })
        void useStore.getState().fetchRuns()
        void get().refreshStatus()
      }
    },

    stopImprove: () => get().abort?.abort(),

    explain: async () => {
      const imp = get().imp
      if (!imp?.result || imp.explaining || !available()) return
      patchImp({ explaining: true, explainError: null })
      try {
        const r = await assistantApi.explain(imp.result.set_id)
        patchImp({ explain: r, explaining: false })
      } catch (e) {
        patchImp({ explaining: false, explainError: (e as Error).message })
        if (isCap(e)) set({ capHit: true })
      }
      void get().refreshStatus()
    },

    openVariantRun: async (runId) => {
      await useStore.getState().loadRun(runId)
      set({ open: false })
    },

    applyVariant: async (runId) => {
      try {
        const r = await api.run(runId)
        if (isPf(r)) await useStore.getState().applyDraft('portfolio', r.config.options, r.config.portfolio)
        else await useStore.getState().applyDraft('options', r.config, null)
        set({ open: false })
      } catch (e) {
        patchImp({ error: (e as Error).message })
      }
    },
  }

  async function loadSet(setId: string) {
    patchImp({ loading: true })
    try {
      const result = await assistantApi.improveSet(setId)
      const base = useStore.getState().runs.find((r) => r.id === result.baseline_run_id)
      const imp = get().imp
      if (imp && !imp.runId) {
        let label = base?.label
        let kind: Mode = base?.kind === 'portfolio' ? 'portfolio' : 'options'
        if (!base) {
          try {
            const r = await api.run(result.baseline_run_id)
            label = r.label
            kind = isPf(r) ? 'portfolio' : 'options'
          } catch {
            /* baseline deleted: keep the set id as the label */
          }
        }
        patchImp({ runId: result.baseline_run_id, runLabel: label ?? result.baseline_run_id, kind })
      }
      patchImp({
        result,
        variants: result.variants ?? [],
        explain: result.explain ?? null,
        phase: 'done',
        loading: false,
        ideas: get().imp?.ideas ?? false,
      })
    } catch (e) {
      // the set is gone (or the server forgot it): start fresh
      const sets = { ...get().sets }
      for (const [k, v] of Object.entries(sets)) if (v === setId) delete sets[k]
      saveSets(sets)
      set({ sets })
      patchImp({ loading: false, error: e instanceof ApiError && e.status === 404 ? null : (e as Error).message })
    }
  }
})

function defaultsOf(r: DraftResponse): Record<string, unknown> {
  const o: Record<string, unknown> = {}
  for (const q of r.questions ?? []) o[q.field] = q.default
  return o
}

export function dailyCap(s: AssistantStatus | null): number | null {
  const l = s?.limits
  if (!l) return null
  const v = l.daily_tokens ?? l.daily_token_cap ?? l.ASSISTANT_DAILY_TOKENS ?? l.tokens_per_day
  return typeof v === 'number' && v > 0 ? v : null
}
