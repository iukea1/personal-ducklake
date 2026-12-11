/**
 * Config JSON: copy, download or import a backtest config in the format of optlab/configio.py (the CLI's format:
 * `uv run python -m optlab.cli run|validate|export|check`, docs/DEBUGGING.md §10).
 *
 *   {"version": 1, "kind": "options" | "portfolio", "label"?, "portfolio"?: {...}, "options": {...} | null, "expect"?}
 *
 * Import also accepts a full run JSON (its `config`) and the API request bodies. The server validates on run, with
 * the same rules as `optlab validate`; this dialog only reports fields the server doesn't know (they are dropped).
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { useStore } from '../store'
import { isPf, pfRequest } from '../lib/portfolio'
import type { AnyRun, Config, Meta, Mode, PortfolioConfig } from '../types'
import { Banner, Button, cx, Icon, Segmented } from './ui'

interface ConfigDoc {
  version: 1
  kind: Mode
  label?: string
  portfolio?: PortfolioConfig
  options: Partial<Config> | null
  expect?: Record<string, number>
  source?: Record<string, unknown>
}

/** Fields a saved run can lack because they were added later: the value that reproduces it (configio.LEGACY_MISSING). */
const LEGACY_MISSING: Record<string, unknown> = { cc_reenter_after_rebuy: false }

type Obj = Record<string, unknown>
const isObj = (x: unknown): x is Obj => typeof x === 'object' && x !== null && !Array.isArray(x)

function withLegacy(o: Obj | null, meta: Meta): Obj | null {
  if (!o) return o
  const out = { ...o }
  for (const [k, v] of Object.entries(LEGACY_MISSING)) if (!(k in out) && k in meta.defaults) out[k] = v
  return out
}

/** A saved run as a config doc: every field explicit, with its result as `expect` (so `optlab run` checks it). */
function runDoc(run: AnyRun, meta: Meta): ConfigDoc {
  const st = run.stats as unknown as Obj
  const expect = { final_equity: Math.round((st.final_equity as number) * 100) / 100, trades: (st.trades as number) ?? 0 }
  const source = { id: run.id, created_at: run.created_at, lake_snapshot: (run as unknown as Obj).lake_snapshot }
  if (isPf(run)) {
    const c = run.config as unknown as { portfolio: PortfolioConfig; options: Obj | null }
    const o = withLegacy(c.options, meta)
    return { version: 1, kind: 'portfolio', label: run.label, portfolio: c.portfolio,
      options: o ? ({ ...meta.defaults, ...o } as Config) : null, expect, source }
  }
  const o = withLegacy(run.config as unknown as Obj, meta)
  return { version: 1, kind: 'options', label: run.label, options: { ...meta.defaults, ...o } as Config, expect, source }
}

interface Parsed {
  mode: Mode
  options: Partial<Config> | null
  portfolio: Partial<PortfolioConfig> | null
  label?: string
  notes: string[]
}

/** Any accepted shape -> builder settings (same shapes as configio.parse). Throws with a readable message. */
export function parseConfigJson(text: string, meta: Meta): Parsed {
  let doc: unknown
  try {
    doc = JSON.parse(text)
  } catch (e) {
    throw new Error(`Not valid JSON: ${(e as Error).message}`)
  }
  if (!isObj(doc)) throw new Error('A config must be a JSON object.')
  const notes: string[] = []
  const oKeys = new Set(Object.keys(meta.defaults))
  const pKeys = new Set(Object.keys(meta.portfolio?.defaults ?? {}))
  let mode: Mode
  let options: Obj | null
  let portfolio: Obj | null = null
  let label: string | undefined
  const cfg = doc.config
  if (isObj(cfg) && 'id' in doc && ('stats' in doc || 'created_at' in doc)) {
    mode = doc.kind === 'portfolio' ? 'portfolio' : 'options'
    options = withLegacy(mode === 'portfolio' ? ((cfg.options as Obj) ?? null) : cfg, meta)
    portfolio = mode === 'portfolio' ? ((cfg.portfolio as Obj) ?? {}) : null
    label = typeof doc.label === 'string' ? doc.label : undefined
    notes.push(`Read the config of run ${String(doc.id)}.`)
  } else if ('version' in doc || 'kind' in doc) {
    if (doc.version !== undefined && doc.version !== 1) throw new Error(`version ${String(doc.version)} is not supported (1 is).`)
    if (doc.kind !== 'options' && doc.kind !== 'portfolio') throw new Error('kind must be "options" or "portfolio".')
    mode = doc.kind
    options = isObj(doc.options) ? doc.options : mode === 'options' ? {} : null
    portfolio = mode === 'portfolio' ? (isObj(doc.portfolio) ? doc.portfolio : {}) : null
    label = typeof doc.label === 'string' ? doc.label : undefined
  } else if (isObj(cfg)) {
    mode = 'options'
    options = cfg
    label = typeof doc.label === 'string' ? doc.label : undefined
  } else if ('portfolio' in doc) {
    mode = 'portfolio'
    portfolio = isObj(doc.portfolio) ? doc.portfolio : {}
    options = isObj(doc.options) ? doc.options : null
    label = typeof doc.label === 'string' ? doc.label : undefined
  } else if (Object.keys(doc).every((k) => oKeys.has(k))) {
    mode = 'options'
    options = doc
  } else if (Object.keys(doc).every((k) => pKeys.has(k))) {
    mode = 'portfolio'
    portfolio = doc
    options = null
  } else {
    throw new Error('Not a recognised config: expected {"version": 1, "kind": …}, a run JSON or an API request body.')
  }
  if (mode === 'portfolio' && !meta.portfolio) throw new Error('This server has no portfolio mode.')
  const unknown = [
    ...Object.keys(options ?? {}).filter((k) => !oKeys.has(k)).map((k) => `options.${k}`),
    ...Object.keys(portfolio ?? {}).filter((k) => !pKeys.has(k)).map((k) => `portfolio.${k}`),
  ]
  if (unknown.length) notes.push(`Ignored unknown field${unknown.length > 1 ? 's' : ''}: ${unknown.join(', ')}.`)
  const st = options?.structure
  if (typeof st === 'string' && !meta.structures.some((s) => s.name === st))
    notes.push(`Unknown structure "${st}": the default is used.`)
  if (mode === 'options' && st && meta.structures.find((s) => s.name === st)?.portfolio_only)
    notes.push(`${String(st)} needs portfolio mode; the run will be rejected.`)
  return {
    mode,
    options: options as Partial<Config> | null,
    portfolio: portfolio as Partial<PortfolioConfig> | null,
    label,
    notes,
  }
}

async function copyText(text: string, area: HTMLTextAreaElement | null): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text)
    return true
  } catch {
    // http on a LAN address is not a secure context: fall back to selecting the text area
    if (!area) return false
    area.focus()
    area.select()
    try {
      return document.execCommand('copy')
    } catch {
      return false
    }
  }
}

function download(name: string, text: string) {
  const url = URL.createObjectURL(new Blob([text], { type: 'application/json' }))
  const a = document.createElement('a')
  a.href = url
  a.download = name
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

type Tab = 'export' | 'import'
type Source = 'builder' | 'run'

function ConfigDialog({ onClose }: { onClose: () => void }) {
  const meta = useStore((s) => s.meta)
  const mode = useStore((s) => s.mode)
  const config = useStore((s) => s.config)
  const pf = useStore((s) => s.pf)
  const overlay = useStore((s) => s.overlay)
  const overlayOn = useStore((s) => s.overlayOn)
  const run = useStore((s) => (s.mode === 'portfolio' ? s.pfRun : s.run))
  const label = useStore((s) => (s.mode === 'portfolio' ? s.pfLabel : s.label))
  const applyDraft = useStore((s) => s.applyDraft)
  const [tab, setTab] = useState<Tab>('export')
  const [source, setSource] = useState<Source>('builder')
  const [copied, setCopied] = useState<string | null>(null)
  const [input, setInput] = useState('')
  const [err, setErr] = useState<string | null>(null)
  const [notes, setNotes] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const area = useRef<HTMLTextAreaElement>(null)
  const fileRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    const fn = (e: KeyboardEvent) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', fn)
    return () => window.removeEventListener('keydown', fn)
  }, [onClose])

  const doc = useMemo<ConfigDoc | null>(() => {
    if (!meta) return null
    if (source === 'run' && run) return runDoc(run, meta)
    const lab = label.trim() || undefined
    if (mode === 'portfolio' && pf) {
      return { version: 1, kind: 'portfolio', ...(lab ? { label: lab } : {}), portfolio: pf,
        options: pfRequest(pf, overlay, overlayOn).options as Config | null }
    }
    return config ? { version: 1, kind: 'options', ...(lab ? { label: lab } : {}), options: config } : null
  }, [meta, source, run, mode, pf, overlay, overlayOn, config, label])
  const text = doc ? JSON.stringify(doc, null, 2) : ''
  const fname = `optlab-${doc?.kind ?? 'config'}-${source === 'run' && run ? run.id : new Date().toISOString().slice(0, 10)}.json`

  const flash = (s: string) => {
    setCopied(s)
    setTimeout(() => setCopied(null), 1800)
  }

  const doImport = async () => {
    if (!meta) return
    setErr(null)
    setNotes([])
    let p: Parsed
    try {
      p = parseConfigJson(input, meta)
    } catch (e) {
      setErr((e as Error).message)
      return
    }
    setBusy(true)
    try {
      await applyDraft(p.mode, p.options, p.portfolio)
      const st = useStore.getState()
      // loading a new ticker re-clamps the options range to its data: put the imported range back
      if (p.mode === 'options' && p.options) {
        const r: Partial<Config> = {}
        if (typeof p.options.start === 'string') r.start = p.options.start
        if (typeof p.options.end === 'string') r.end = p.options.end
        if (Object.keys(r).length) st.patch(r)
      }
      if (p.label) (p.mode === 'portfolio' ? st.setPfLabel : st.setLabel)(p.label)
      if (p.notes.length) setNotes([...p.notes, `Loaded into the ${p.mode} builder.`])
      else onClose()
    } catch (e) {
      setErr((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto p-3 pt-16 sm:p-6 sm:pt-20">
      <div className="fixed inset-0 bg-black/50" onClick={onClose} />
      <section
        role="dialog"
        aria-modal="true"
        aria-label="Config JSON"
        className="relative flex w-full max-w-[680px] min-w-0 flex-col rounded-xl border border-line bg-panel shadow-card"
      >
        <div className="flex h-14 items-center gap-2 border-b border-line px-3">
          <h2 className="px-1 text-sm font-semibold text-fg">Config JSON</h2>
          <div className="w-[11rem]">
            <Segmented<Tab>
              label="Export or import"
              size="sm"
              value={tab}
              onChange={setTab}
              options={[
                { value: 'export', label: 'Export' },
                { value: 'import', label: 'Import' },
              ]}
            />
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close config JSON"
            className="ml-auto flex size-10 items-center justify-center rounded-md text-muted hover:bg-raised hover:text-fg"
          >
            <Icon name="close" />
          </button>
        </div>

        {tab === 'export' ? (
          <div className="flex min-w-0 flex-col gap-3 p-3 sm:p-4">
            <div className="flex flex-wrap items-center gap-2">
              {run ? (
                <div className="w-full sm:w-[17rem]">
                  <Segmented<Source>
                    label="Config source"
                    size="sm"
                    value={source}
                    onChange={setSource}
                    options={[
                      { value: 'builder', label: 'Builder settings' },
                      { value: 'run', label: 'Shown run' },
                    ]}
                  />
                </div>
              ) : (
                <span className="text-xs text-muted">The {mode} builder's settings</span>
              )}
              <span className="text-xs text-faint">
                {source === 'run' && run ? `run ${run.id}, with its result as "expect"` : 'every field explicit'}
              </span>
            </div>
            <textarea
              ref={area}
              readOnly
              aria-label="Config JSON to copy"
              value={text}
              spellCheck={false}
              className="h-72 w-full min-w-0 resize-y rounded-lg border border-line bg-panel-2 p-2 font-mono text-[12px] leading-snug text-fg outline-none focus:border-accent"
            />
            <div className="flex flex-wrap items-center gap-2">
              <Button
                variant="primary"
                disabled={!text}
                onClick={async () => flash((await copyText(text, area.current)) ? 'Copied' : 'Select the text and copy it')}
              >
                <Icon name={copied === 'Copied' ? 'check' : 'open'} /> Copy config JSON
              </Button>
              <Button disabled={!text} onClick={() => download(fname, text + '\n')}>
                <Icon name="download" /> Download
              </Button>
              {copied && <span className="text-xs text-muted">{copied}</span>}
            </div>
            <p className="text-xs break-all text-faint">
              Run it from a shell: <code className="text-muted">cd backtest && uv run python -m optlab.cli run {fname}</code>
            </p>
          </div>
        ) : (
          <div className="flex min-w-0 flex-col gap-3 p-3 sm:p-4">
            <p className="text-xs text-muted">
              Paste a config (<code>{'{"version": 1, "kind": …}'}</code>), a run JSON downloaded from Optlab, or an API request
              body. It replaces the matching builder's settings; nothing runs until you press Run.
            </p>
            <textarea
              aria-label="Config JSON to import"
              value={input}
              onChange={(e) => setInput(e.target.value)}
              placeholder='{"version": 1, "kind": "options", "options": {"put_delta": 0.2}}'
              spellCheck={false}
              className="h-56 w-full min-w-0 resize-y rounded-lg border border-line bg-panel-2 p-2 font-mono text-[12px] leading-snug text-fg outline-none focus:border-accent"
            />
            <input
              ref={fileRef}
              type="file"
              accept=".json,application/json"
              className="hidden"
              onChange={async (e) => {
                const f = e.target.files?.[0]
                if (f) setInput(await f.text())
                e.target.value = ''
              }}
            />
            {err && <Banner tone="error">{err}</Banner>}
            {notes.length > 0 && (
              <Banner tone="info">
                {notes.map((n) => (
                  <div key={n}>{n}</div>
                ))}
              </Banner>
            )}
            <div className="flex flex-wrap items-center gap-2">
              <Button variant="primary" disabled={!input.trim() || busy} onClick={doImport}>
                <Icon name="apply" /> Load into builder
              </Button>
              <Button onClick={() => fileRef.current?.click()}>
                <Icon name="plus" /> Choose file
              </Button>
              {notes.length > 0 && (
                <Button variant="ghost" className="ml-auto" onClick={onClose}>
                  Done
                </Button>
              )}
            </div>
          </div>
        )}
      </section>
    </div>
  )
}

/** The top-bar button that opens the dialog (options and portfolio modes). */
export function ConfigJsonButton() {
  const [open, setOpen] = useState(false)
  const mode = useStore((s) => s.mode)
  if (mode === 'market') return null
  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        aria-label="Config JSON: copy, download or import"
        title="Config JSON: copy, download or import a backtest config"
        className={cx('flex size-10 items-center justify-center rounded-md text-muted hover:bg-raised hover:text-fg sm:size-9')}
      >
        <span className="font-mono text-[13px] font-semibold">{'{ }'}</span>
      </button>
      {/* portal: the sticky top bar's backdrop-filter would otherwise contain (and clip) a fixed dialog */}
      {open && createPortal(<ConfigDialog onClose={() => setOpen(false)} />, document.body)}
    </>
  )
}
