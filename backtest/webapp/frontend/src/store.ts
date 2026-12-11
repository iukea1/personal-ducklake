import { create } from 'zustand'
import { api } from './api'
import { FIELDS, NULLABLE } from './lib/fields'
import { isPf, pfRequest, sumWeights } from './lib/portfolio'
import type {
  CcPreviewRow,
  AnyRun, AppMode, Config, ConfigKey, Holding, MarketData, Meta, Mode, PfRun, PortfolioConfig, Run, RunSummary, SweepResult, SymbolInfo,
  TickerInfo,
} from './types'

const LS = {
  config: 'optlab.config',
  preset: 'optlab.preset',
  memory: 'optlab.optMemory',
  theme: 'optlab.theme',
  lastRun: 'optlab.lastRun',
  tab: 'optlab.tab',
  mode: 'optlab.mode',
  pf: 'optlab.pf',
  pfPreset: 'optlab.pfPreset',
  overlay: 'optlab.overlay',
  overlayOn: 'optlab.overlayOn',
  overlayPreset: 'optlab.overlayPreset',
  pfLastRun: 'optlab.pfLastRun',
  pfTab: 'optlab.pfTab',
  symbols: 'optlab.symbols',
}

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
    if (v === null || v === undefined) localStorage.removeItem(k)
    else localStorage.setItem(k, JSON.stringify(v))
  } catch {
    /* storage unavailable: settings just won't persist */
  }
}

export type Theme = 'dark' | 'light'
export type ResultTab = 'equity' | 'trades' | 'risk' | 'exits' | 'regimes' | 'data' | 'sweep' | 'export' | 'journal'
  | 'anatomy' // anatomy tab (components/anatomy)
  | 'exposure' // exposure tab
  | 'intraday' // intraday tab (components/intraday)
export type PfTab =
  | 'equity' | 'allocation' | 'attribution' | 'financing' | 'rebalances' | 'trades' | 'rules' | 'sweep' | 'export'
  | 'journal' // audit journal (components/journal)
  | 'anatomy' // anatomy tab (components/anatomy)
  | 'exposure' // exposure tab
  | 'intraday' // intraday tab (components/intraday)

/** Fields a preset does not override: they describe the account and data range, not the strategy. */
const KEEP_ON_PRESET: ConfigKey[] = ['ticker', 'start', 'end', 'capital']

function modeFromHash(): AppMode | null {
  const h = window.location.hash.replace(/^#\/?/, '').split('/')[0] // #/market/<tab>: the tab is the Market view's
  return h === 'portfolio' || h === 'options' || h === 'market' ? h : null
}
function writeHash(mode: AppMode) {
  const want = `#/${mode}`
  if (mode === 'market' && window.location.hash.startsWith('#/market/')) return // keep the Market tab
  if (window.location.hash !== want) history.replaceState(null, '', want)
}

interface State {
  meta: Meta | null
  metaError: string | null
  theme: Theme
  mode: AppMode
  config: Config | null
  presetName: string | null
  optMemory: Partial<Record<ConfigKey, number>>

  ticker: TickerInfo | null
  tickerLoading: string | null
  tickerSince: number
  tickerError: string | null

  asOf: string | null

  run: Run | null
  running: boolean
  runSince: number
  runError: string | null
  label: string

  runs: RunSummary[]
  runsLoading: boolean
  drawerOpen: boolean

  tab: ResultTab
  sweep: SweepResult | null
  sweepRunning: boolean
  sweepError: string | null
  sweepForRun: string | null

  /* portfolio mode */
  pf: PortfolioConfig | null
  pfPresetName: string | null
  overlay: Config | null
  overlayOn: boolean
  overlayPresetName: string | null
  pfAsOf: string | null
  /** the snapshot's covered-call rows (one per holding), for the builder's under-100-shares warning */
  pfCover: CcPreviewRow[] | null
  pfRun: PfRun | null
  pfRunning: boolean
  pfRunSince: number
  pfRunError: string | null
  pfLabel: string
  pfTab: PfTab
  pfSweep: SweepResult | null
  pfSweepRunning: boolean
  pfSweepError: string | null
  symbols: Record<string, SymbolInfo>

  /* market section */
  market: MarketData | null
  marketLoading: boolean
  marketError: string | null

  init: () => Promise<void>
  setTheme: (t: Theme) => void
  setMode: (m: AppMode) => void
  loadMarket: (refresh?: boolean) => Promise<void>
  setField: <K extends ConfigKey>(k: K, v: Config[K]) => void
  patch: (p: Partial<Config>) => void
  toggleOptional: (k: ConfigKey, on: boolean) => void
  applyPreset: (name: string) => void
  loadTicker: (sym: string) => Promise<void>
  refreshTicker: () => Promise<void>
  setAsOf: (d: string | null) => void
  setLabel: (s: string) => void
  runBacktest: () => Promise<void>
  runActive: () => Promise<void>
  fetchRuns: () => Promise<void>
  loadRun: (id: string) => Promise<void>
  deleteRun: (id: string) => Promise<void>
  setDrawer: (open: boolean) => void
  setTab: (t: ResultTab) => void
  runSweep: (param: string, values: number[]) => Promise<void>

  patchPf: (p: Partial<PortfolioConfig>) => void
  setHoldings: (h: Holding[]) => void
  applyPfPreset: (name: string) => void
  setOverlayOn: (on: boolean) => void
  setOverlayField: <K extends ConfigKey>(k: K, v: Config[K]) => void
  patchOverlay: (p: Partial<Config>) => void
  toggleOverlayOptional: (k: ConfigKey, on: boolean) => void
  applyOverlayPreset: (name: string) => void
  setPfAsOf: (d: string | null) => void
  setPfLabel: (s: string) => void
  runPortfolio: () => Promise<void>
  setPfTab: (t: PfTab) => void
  runPfSweep: (param: string, values: number[]) => Promise<void>
  rememberSymbols: (list: SymbolInfo[]) => void
  /** Replace a builder with a (partial) config from the assistant and switch to its mode. */
  applyDraft: (mode: Mode, options: Partial<Config> | null, portfolio: Partial<PortfolioConfig> | null) => Promise<void>
}

function applyTheme(t: Theme) {
  document.documentElement.dataset.theme = t
}

const initialTheme: Theme = lsGet<string>(LS.theme) === 'light' ? 'light' : 'dark'
applyTheme(initialTheme)

const savedMode = lsGet<AppMode>(LS.mode)
const initialMode: AppMode =
  modeFromHash() ?? (savedMode === 'portfolio' || savedMode === 'market' ? savedMode : 'options')

/** A full options Config from defaults plus a partial, dropping keys the server does not know. */
function fullConfig(meta: Meta, ...parts: (Partial<Config> | null | undefined)[]): Config {
  const c = { ...meta.defaults } as Config
  for (const p of parts) if (p) Object.assign(c, p)
  for (const k of Object.keys(c)) if (!(k in meta.defaults)) delete (c as unknown as Record<string, unknown>)[k]
  if (!meta.structures.some((s) => s.name === c.structure)) c.structure = meta.defaults.structure
  return c
}

function fullPf(meta: Meta, ...parts: (Partial<PortfolioConfig> | null | undefined)[]): PortfolioConfig | null {
  const d = meta.portfolio?.defaults
  if (!d) return null
  const c = { ...d } as PortfolioConfig
  for (const p of parts) if (p) Object.assign(c, p)
  for (const k of Object.keys(c)) if (!(k in d)) delete (c as unknown as Record<string, unknown>)[k]
  c.holdings = (c.holdings ?? []).map((h) => ({ symbol: h.symbol, weight: h.weight }))
  return c
}

/** Turn a nullable field on (with the remembered value) or off (remembering it). */
function toggleOpt(
  c: Config,
  k: ConfigKey,
  on: boolean,
  memory: Partial<Record<ConfigKey, number>>,
): { config: Config; memory: Partial<Record<ConfigKey, number>> } {
  const cur = c[k] as number | null
  if (on) return { config: { ...c, [k]: memory[k] ?? FIELDS[k]?.onDefault ?? 0 }, memory }
  const mem = { ...memory }
  if (typeof cur === 'number') mem[k] = cur
  return { config: { ...c, [k]: null }, memory: mem }
}

export const useStore = create<State>((set, get) => ({
  meta: null,
  metaError: null,
  theme: initialTheme,
  mode: initialMode,
  config: null,
  presetName: lsGet<string>(LS.preset),
  optMemory: lsGet<Partial<Record<ConfigKey, number>>>(LS.memory) ?? {},

  ticker: null,
  tickerLoading: null,
  tickerSince: 0,
  tickerError: null,

  asOf: null,

  run: null,
  running: false,
  runSince: 0,
  runError: null,
  label: '',

  runs: [],
  runsLoading: false,
  drawerOpen: false,

  tab: (lsGet<ResultTab>(LS.tab) ?? 'equity') as ResultTab,
  sweep: null,
  sweepRunning: false,
  sweepError: null,
  sweepForRun: null,

  pf: null,
  pfPresetName: lsGet<string>(LS.pfPreset),
  overlay: null,
  overlayOn: lsGet<boolean>(LS.overlayOn) ?? false,
  overlayPresetName: lsGet<string>(LS.overlayPreset),
  pfAsOf: null,
  pfCover: null,
  pfRun: null,
  pfRunning: false,
  pfRunSince: 0,
  pfRunError: null,
  pfLabel: '',
  pfTab: (lsGet<PfTab>(LS.pfTab) ?? 'equity') as PfTab,
  pfSweep: null,
  pfSweepRunning: false,
  pfSweepError: null,
  symbols: lsGet<Record<string, SymbolInfo>>(LS.symbols) ?? {},

  market: null,
  marketLoading: false,
  marketError: null,

  init: async () => {
    let meta: Meta
    try {
      meta = await api.meta()
    } catch (e) {
      set({ metaError: (e as Error).message })
      return
    }
    const saved = lsGet<Partial<Config>>(LS.config)
    const base = meta.presets[0]?.config ?? meta.defaults
    const config = fullConfig(meta, saved ? null : base, saved)
    const presetName = get().presetName ?? meta.presets[0]?.name ?? null

    // portfolio mode: saved settings, else the first preset
    let pf: PortfolioConfig | null = null
    let overlay: Config | null = null
    let { overlayOn, pfPresetName } = get()
    if (meta.portfolio) {
      const savedPf = lsGet<Partial<PortfolioConfig>>(LS.pf)
      const p0 = meta.portfolio.presets[0]
      pf = fullPf(meta, savedPf ? null : p0?.portfolio, savedPf)
      const savedOv = lsGet<Partial<Config>>(LS.overlay)
      const firstOv = meta.portfolio.presets.find((p) => p.options)?.options
      overlay = fullConfig(meta, savedOv ? null : firstOv ?? { ticker: 'SPY' }, savedOv)
      if (!savedPf) {
        overlayOn = !!p0?.options
        pfPresetName = p0?.name ?? null
      }
      lsSet(LS.pf, pf)
      lsSet(LS.overlay, overlay)
    }
    const cur = get().mode
    const mode = meta.portfolio || cur !== 'portfolio' ? cur : 'options'
    writeHash(mode)
    set({ meta, config, presetName, metaError: null, pf, overlay, overlayOn, pfPresetName, mode })
    lsSet(LS.config, config)
    void get().loadTicker(config.ticker)
    void get().fetchRuns()
    const restore = (key: string, want: 'options' | 'portfolio') => {
      const id = lsGet<string>(key)
      if (!id) return
      api
        .run(id)
        .then((r) => {
          if (want === 'portfolio' && isPf(r)) {
            if (!get().pfRun) set({ pfRun: r })
          } else if (want === 'options' && !isPf(r)) {
            if (!get().run) set({ run: r })
          }
        })
        .catch(() => lsSet(key, null))
    }
    restore(LS.lastRun, 'options')
    if (meta.portfolio) restore(LS.pfLastRun, 'portfolio')
  },

  setTheme: (theme) => {
    applyTheme(theme)
    lsSet(LS.theme, theme)
    set({ theme })
  },

  setMode: (mode) => {
    if (mode === 'portfolio' && get().meta && !get().meta?.portfolio) return
    lsSet(LS.mode, mode)
    writeHash(mode)
    set({ mode })
  },

  loadMarket: async (refresh = false) => {
    if (get().marketLoading) return
    set({ marketLoading: true, marketError: null })
    try {
      const market = await api.market(refresh)
      set({ market, marketLoading: false })
    } catch (e) {
      set({ marketLoading: false, marketError: (e as Error).message })
    }
  },

  setField: (k, v) => {
    const c = get().config
    if (!c) return
    const config = { ...c, [k]: v }
    lsSet(LS.config, config)
    set({ config })
  },

  patch: (p) => {
    const c = get().config
    if (!c) return
    const config = { ...c, ...p }
    lsSet(LS.config, config)
    set({ config })
  },

  toggleOptional: (k, on) => {
    const { config, optMemory } = get()
    if (!config) return
    const r = toggleOpt(config, k, on, optMemory)
    lsSet(LS.memory, r.memory)
    lsSet(LS.config, r.config)
    set({ config: r.config, optMemory: r.memory })
  },

  applyPreset: (name) => {
    const { meta, config } = get()
    const p = meta?.presets.find((x) => x.name === name)
    if (!meta || !p || !config) return
    const next: Config = { ...meta.defaults, ...p.config }
    for (const k of KEEP_ON_PRESET) (next as unknown as Record<string, unknown>)[k] = config[k]
    // switched-off optional fields remember the preset's value only when it has one
    const mem = { ...get().optMemory }
    for (const k of NULLABLE) if (typeof next[k] === 'number') mem[k] = next[k] as number
    lsSet(LS.config, next)
    lsSet(LS.preset, name)
    lsSet(LS.memory, mem)
    set({ config: next, presetName: name, optMemory: mem })
  },

  loadTicker: async (sym) => {
    sym = sym.trim().toUpperCase()
    if (!sym) return
    set({ tickerLoading: sym, tickerSince: Date.now(), tickerError: null })
    try {
      const info = await api.ticker(sym)
      if (get().tickerLoading !== sym) return
      const c = get().config
      const patch: Partial<Config> = { ticker: info.ticker }
      if (c) {
        // keep the backtest range inside the data
        const lo = info.options_start
        const hi = info.last_date
        if (c.end > hi || c.ticker !== info.ticker) patch.end = hi
        if (c.start < lo) patch.start = lo
        if ((patch.start ?? c.start) >= (patch.end ?? c.end)) patch.start = lo
      }
      set({ ticker: info, tickerLoading: null, asOf: null })
      get().patch(patch)
    } catch (e) {
      if (get().tickerLoading !== sym) return
      set({ tickerLoading: null, tickerError: `${sym}: ${(e as Error).message}` })
    }
  },

  refreshTicker: async () => {
    const t = get().ticker
    if (!t) return
    set({ tickerLoading: t.ticker, tickerSince: Date.now(), tickerError: null })
    try {
      const info = await api.refresh(t.ticker)
      set({ ticker: info, tickerLoading: null })
    } catch (e) {
      set({ tickerLoading: null, tickerError: (e as Error).message })
    }
  },

  setAsOf: (asOf) => set({ asOf }),
  setLabel: (label) => set({ label }),

  runBacktest: async () => {
    const { config, running, label } = get()
    if (!config || running) return
    set({ running: true, runSince: Date.now(), runError: null })
    try {
      const run = await api.backtest(config, label.trim() || undefined)
      lsSet(LS.lastRun, run.id)
      set({ run, running: false, label: '', sweep: null, sweepError: null })
      void get().fetchRuns()
    } catch (e) {
      set({ running: false, runError: (e as Error).message })
    }
  },

  runActive: async () => {
    const m = get().mode
    if (m === 'market') return
    return m === 'portfolio' ? get().runPortfolio() : get().runBacktest()
  },

  fetchRuns: async () => {
    set({ runsLoading: true })
    try {
      const runs = await api.runs()
      set({ runs, runsLoading: false })
    } catch {
      set({ runsLoading: false })
    }
  },

  loadRun: async (id) => {
    try {
      const r: AnyRun = await api.run(id)
      if (isPf(r)) {
        lsSet(LS.pfLastRun, r.id)
        set({ pfRun: r, pfRunError: null, pfSweep: null, pfSweepError: null })
        get().setMode('portfolio')
      } else {
        lsSet(LS.lastRun, r.id)
        set({ run: r, runError: null, sweep: null, sweepError: null })
        get().setMode('options')
      }
    } catch (e) {
      if (get().mode === 'portfolio') set({ pfRunError: (e as Error).message })
      else set({ runError: (e as Error).message })
    }
  },

  deleteRun: async (id) => {
    await api.deleteRun(id)
    if (get().run?.id === id) {
      lsSet(LS.lastRun, null)
      set({ run: null })
    }
    if (get().pfRun?.id === id) {
      lsSet(LS.pfLastRun, null)
      set({ pfRun: null })
    }
    set({ runs: get().runs.filter((r) => r.id !== id) })
  },

  setDrawer: (drawerOpen) => set({ drawerOpen }),
  setTab: (tab) => {
    lsSet(LS.tab, tab)
    set({ tab })
  },

  runSweep: async (param, values) => {
    const { run, config } = get()
    const base = run?.config ?? config
    if (!base) return
    set({ sweepRunning: true, sweepError: null })
    try {
      const sweep = await api.sweep(base, param, values)
      set({ sweep, sweepRunning: false, sweepForRun: run?.id ?? null })
    } catch (e) {
      set({ sweepRunning: false, sweepError: (e as Error).message })
    }
  },

  /* ------------------------------------------------------------------------------------- portfolio */

  patchPf: (p) => {
    const c = get().pf
    if (!c) return
    const pf = { ...c, ...p }
    lsSet(LS.pf, pf)
    set({ pf })
  },

  setHoldings: (holdings) => get().patchPf({ holdings }),

  applyPfPreset: (name) => {
    const { meta, pf, overlay, pfPresetName } = get()
    const p = meta?.portfolio?.presets.find((x) => x.name === name)
    if (!meta || !p || !pf) return
    // keep the user's capital, unless the preset is sized for its own (KO covered call: $62k ≈ 1,000 shares);
    // leaving such a preset with its capital untouched goes back to the default capital
    const dflt = meta.portfolio?.defaults.capital
    const ownCap = (x?: { portfolio: Partial<PortfolioConfig> }) =>
      x?.portfolio.capital !== undefined && x.portfolio.capital !== dflt ? x.portfolio.capital : null
    const prev = ownCap(meta.portfolio?.presets.find((x) => x.name === pfPresetName))
    const keep = prev !== null && pf.capital === prev ? dflt : pf.capital
    const next = fullPf(meta, p.portfolio, ownCap(p) !== null ? null : { capital: keep })!
    // a preset with its own overlay replaces the user's; a holdings-only preset leaves the overlay (on/off and its
    // settings) as the user set it, so picking "Megacap tech" doesn't silently drop configured covered calls
    const on = p.options ? true : get().overlayOn
    const ov = p.options ? fullConfig(meta, p.options) : overlay
    lsSet(LS.pf, next)
    lsSet(LS.overlay, ov)
    lsSet(LS.overlayOn, on)
    lsSet(LS.pfPreset, name)
    set({ pf: next, overlay: ov, overlayOn: on, pfPresetName: name })
  },

  setOverlayOn: (on) => {
    lsSet(LS.overlayOn, on)
    set({ overlayOn: on })
  },

  setOverlayField: (k, v) => get().patchOverlay({ [k]: v } as Partial<Config>),

  patchOverlay: (p) => {
    const c = get().overlay
    if (!c) return
    const overlay = { ...c, ...p }
    lsSet(LS.overlay, overlay)
    set({ overlay })
  },

  toggleOverlayOptional: (k, on) => {
    const { overlay, optMemory } = get()
    if (!overlay) return
    const r = toggleOpt(overlay, k, on, optMemory)
    lsSet(LS.memory, r.memory)
    lsSet(LS.overlay, r.config)
    set({ overlay: r.config, optMemory: r.memory })
  },

  applyOverlayPreset: (name) => {
    const { meta, overlay } = get()
    const p = meta?.presets.find((x) => x.name === name)
    if (!meta || !p || !overlay) return
    const next = fullConfig(meta, p.config)
    for (const k of KEEP_ON_PRESET) (next as unknown as Record<string, unknown>)[k] = overlay[k]
    lsSet(LS.overlay, next)
    lsSet(LS.overlayPreset, name)
    set({ overlay: next, overlayPresetName: name })
  },

  setPfAsOf: (pfAsOf) => set({ pfAsOf }),
  setPfLabel: (pfLabel) => set({ pfLabel }),

  runPortfolio: async () => {
    const { pf, overlay, overlayOn, pfRunning, pfLabel } = get()
    if (!pf || pfRunning || sumWeights(pf) > 1 + 1e-6) return
    set({ pfRunning: true, pfRunSince: Date.now(), pfRunError: null })
    try {
      const run = await api.pfBacktest(pfRequest(pf, overlay, overlayOn), pfLabel.trim() || undefined)
      lsSet(LS.pfLastRun, run.id)
      set({ pfRun: run, pfRunning: false, pfLabel: '', pfSweep: null, pfSweepError: null })
      void get().fetchRuns()
    } catch (e) {
      set({ pfRunning: false, pfRunError: (e as Error).message })
    }
  },

  setPfTab: (pfTab) => {
    lsSet(LS.pfTab, pfTab)
    set({ pfTab })
  },

  runPfSweep: async (param, values) => {
    const { pfRun, pf, overlay, overlayOn } = get()
    const base = pfRun?.config ?? (pf ? pfRequest(pf, overlay, overlayOn) : null)
    if (!base) return
    set({ pfSweepRunning: true, pfSweepError: null })
    try {
      const pfSweep = await api.pfSweep(base, param, values)
      set({ pfSweep, pfSweepRunning: false })
    } catch (e) {
      set({ pfSweepRunning: false, pfSweepError: (e as Error).message })
    }
  },

  rememberSymbols: (list) => {
    if (!list.length) return
    const symbols = { ...get().symbols }
    for (const s of list) symbols[s.symbol] = s
    // keep the cache small
    const keys = Object.keys(symbols)
    if (keys.length > 400) for (const k of keys.slice(0, keys.length - 400)) delete symbols[k]
    lsSet(LS.symbols, symbols)
    set({ symbols })
  },

  applyDraft: async (mode, options, portfolio) => {
    const meta = get().meta
    if (!meta) return
    if (mode === 'portfolio' && meta.portfolio) {
      const pf = fullPf(meta, portfolio)!
      const on = !!options
      const overlay = options ? fullConfig(meta, options) : get().overlay
      lsSet(LS.pf, pf)
      lsSet(LS.overlay, overlay)
      lsSet(LS.overlayOn, on)
      lsSet(LS.pfPreset, null)
      set({ pf, overlay, overlayOn: on, pfPresetName: null })
      get().setMode('portfolio')
      return
    }
    const config = fullConfig(meta, options)
    lsSet(LS.config, config)
    lsSet(LS.preset, null)
    set({ config, presetName: null })
    get().setMode('options')
    // a new ticker loads first, so the run button is ready (and the range is clamped to its data)
    if (get().ticker?.ticker !== config.ticker) await get().loadTicker(config.ticker)
  },
}))

// back/forward and hand-edited hashes switch the mode
window.addEventListener('hashchange', () => {
  const m = modeFromHash()
  if (m && m !== useStore.getState().mode) useStore.getState().setMode(m)
})
