import { useEffect, useMemo, useRef, useState } from 'react'
import { GroupCard, Label, NumInput, Segmented, Switch } from '../components/form'
import { SymbolSearch } from '../components/SymbolSearch'
import { Button, Card, ErrorBox, H2, Hypo, Loading, Note } from '../components/ui'
import { DateRange, EnvCtx, OPTION_OVERRIDES, PF_OVERRIDES, isBox, type BuilderEnv } from '../components/widgets'
import { ApiError, api, cached, dropCache, type PlanRequest } from '../lib/api'
import { fmtValue, groupKeys, type Binding, type FieldMeta, type GroupMeta } from '../lib/fields'
import { addYears, int, longDate, money, monthYear, num, pct } from '../lib/format'
import { Link, navigate } from '../lib/router'
import { useAsync } from '../lib/useAsync'
import type { Bounds, Meta, OptPreview, PfPreview, Run, RunSummary, TickerInfo } from '../lib/types'

/**
 * /app/advanced: every setting the Optlab engine has, rendered from /api/meta field metadata, for options on one
 * ticker or a portfolio with an optional options overlay. `?from=<run id>` prefills a saved run's full config.
 */

type Rec = Record<string, unknown>
type Mode = 'options' | 'portfolio'
interface Draft {
  mode: Mode
  opt: Rec
  pf: Rec
  ov: Rec
  overlayOn: boolean
  label: string
  source: string | null
}

const RUN_LIMIT_MS = 10 * 60 * 1000
/** Overlay fields the portfolio decides (webapp/API.md: the overlay inherits them). */
const INHERITED = ['start', 'end', 'capital', 'margin_model', 'pm_move', 'margin_call', 'interest_on_cash'] as const
const OPT_SKIP = new Set(['ticker', 'start', 'end', 'capital'])
const OV_SKIP = new Set(['ticker', 'start', 'end', 'capital'])
const PF_SKIP = new Set(['holdings', 'start', 'end', 'capital', 'benchmark', '@overlay'])

export function AdvancedPage({ fromId }: { fromId: string | null }) {
  const meta = useAsync<Meta>('meta', () => cached('meta', api.meta))
  const bounds = useAsync<Bounds>('bounds:', () => cached('bounds:', () => api.bounds([])))
  const run = useAsync<Run>(fromId ? `run:${fromId}` : null, () => cached(`run:${fromId}`, () => api.run(fromId!)))
  const err = meta.error || bounds.error || run.error
  return (
    <div>
      <p className="text-sm text-muted">
        <Link to="/app/build" className="inline-block py-2 text-accent-ink underline underline-offset-2">
          Guided builder
        </Link>
        <span aria-hidden> / </span>Advanced
      </p>
      <h1 className="text-3xl font-bold tracking-tight sm:text-4xl">Advanced builder</h1>
      <p className="mt-2 max-w-3xl text-[15px] text-muted">
        Every setting the engine supports, on the full data lake: options on one ticker, or a portfolio of holdings with an optional
        options overlay. The right side prices today’s trade before anything runs.
      </p>
      <div className="mt-6">
        {err && <ErrorBox error={fromId && run.error ? `Could not load run ${fromId}: ${run.error}` : err} />}
        {!err && (!meta.data || !bounds.data || (fromId && !run.data)) && <Loading what={fromId ? 'Loading the run and the settings' : 'Loading the settings'} />}
        {meta.data && bounds.data && (!fromId || run.data) && (
          <Advanced key={fromId ?? 'blank'} meta={meta.data} bounds={bounds.data} initial={initialDraft(meta.data, bounds.data, run.data ?? null)} />
        )}
      </div>
    </div>
  )
}

/* ------------------------------------------------------------------------------------------- drafts */

function lastSession(meta: Meta, b: Bounds): string {
  return b.last_session ?? String(meta.defaults.end)
}

function blankDraft(meta: Meta, b: Bounds): Draft {
  const last = lastSession(meta, b)
  const d = meta.defaults
  return {
    mode: 'options',
    opt: { ...d, start: d.start, end: last },
    pf: { ...meta.portfolio.defaults, start: b.stock_start ?? meta.portfolio.defaults.start, end: last },
    ov: { ...d, end: last },
    overlayOn: false,
    label: '',
    source: null,
  }
}

function initialDraft(meta: Meta, b: Bounds, run: Run | null): Draft {
  const d = blankDraft(meta, b)
  if (!run) return d
  const cfg = run.config as Rec
  const label = `${run.label || run.id} (edited)`
  if (run.kind === 'portfolio' || 'portfolio' in cfg) {
    const ov = cfg.options as Rec | null
    return { ...d, mode: 'portfolio', pf: { ...meta.portfolio.defaults, ...(cfg.portfolio as Rec) }, ov: ov ? { ...meta.defaults, ...ov } : d.ov, overlayOn: !!ov, label, source: run.id }
  }
  return { ...d, mode: 'options', opt: { ...meta.defaults, ...cfg }, label, source: run.id }
}

function holdingsOf(pf: Rec): { symbol: string; weight: number }[] {
  return Array.isArray(pf.holdings) ? (pf.holdings as { symbol: string; weight: number }[]) : []
}

function holdingsLabel(pf: Rec): string {
  const h = holdingsOf(pf)
  if (!h.length) return 'Cash'
  return h.map((x) => `${x.symbol} ${Math.round(x.weight * 100)}`).join(' / ')
}

export function buildAdvancedRequest(d: Draft): PlanRequest {
  if (d.mode === 'options') return { mode: 'options', config: d.opt }
  let ov: Rec | null = null
  if (d.overlayOn) {
    ov = { ...d.ov }
    for (const k of INHERITED) if (k in d.pf) ov[k] = d.pf[k]
  }
  return { mode: 'portfolio', portfolio: d.pf, options: ov }
}

function autoLabel(d: Draft): string {
  if (d.mode === 'options') return `${d.opt.ticker} ${d.opt.structure}`
  const base = holdingsLabel(d.pf)
  if (!d.overlayOn) return base
  const s = String(d.ov.structure)
  const covered = s === 'Covered call' || s === 'Collar'
  const multiPut = s === 'Short put' && (d.ov.put_underlyings ?? 'none') !== 'none'
  return `${base} + ${covered || multiPut ? s.toLowerCase() + 's on holdings' : `${d.ov.ticker} ${s.toLowerCase()}`}`
}

/** Server messages (a 400's detail) as single sentences. */
function splitProblems(detail: string): string[] {
  return detail
    .split(/;\s+|(?<=\.)\s+(?=[A-Z])/)
    .map((s) => s.trim())
    .filter(Boolean)
}

const esc = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')

/** Which card owns a server message: the first whose field keys or labels it names. */
function ownerOf(msg: string, owners: { id: string; words: string[] }[]): string | null {
  const m = msg.toLowerCase()
  for (const o of owners)
    for (const w of o.words) {
      const x = w.toLowerCase()
      if (x.length < 3) continue
      if (new RegExp(`(^|[^a-z0-9_])${esc(x)}([^a-z0-9_]|$)`).test(m)) return o.id
    }
  return null
}

function wordsOf(keys: string[], fields: Record<string, FieldMeta>): string[] {
  const out: string[] = []
  for (const k of keys) {
    out.push(k)
    const f = fields[k]
    if (f) {
      if (f.label.length >= 5) out.push(f.label)
      if (f.short.length >= 5) out.push(f.short)
    }
  }
  return out
}

/* ------------------------------------------------------------------------------------------- the builder */

function Advanced({ meta, bounds, initial }: { meta: Meta; bounds: Bounds; initial: Draft }) {
  const [d, setD] = useState<Draft>(initial)
  const last = lastSession(meta, bounds)
  const setOpt = (p: Rec) => setD((x) => ({ ...x, opt: { ...x.opt, ...p } }))
  const setPf = (p: Rec) => setD((x) => ({ ...x, pf: { ...x.pf, ...p } }))
  const setOv = (p: Rec) => setD((x) => ({ ...x, ov: { ...x.ov, ...p } }))
  const structOf = (name: unknown) => meta.structures.find((s) => s.name === name)

  const optB: Binding = { values: d.opt, defaults: meta.defaults, set: (k, v) => setOpt({ [k]: v }), patch: setOpt, scope: 'options', structure: structOf(d.opt.structure) }
  const ovB: Binding = { values: d.ov, defaults: meta.defaults, set: (k, v) => setOv({ [k]: v }), patch: setOv, scope: 'overlay', structure: structOf(d.ov.structure) }
  const pfB: Binding = { values: d.pf, defaults: meta.portfolio.defaults, set: (k, v) => setPf({ [k]: v }), patch: setPf, scope: 'portfolio' }

  // data bounds: the options ticker (its Store: spot, option start, last session), holdings from security_master
  const tkSym = String(d.opt.ticker)
  const tk = useAsync<TickerInfo>(d.mode === 'options' ? `ticker:${tkSym}` : null, () => cached(`ticker:${tkSym}`, () => api.ticker(tkSym)))
  const hold = holdingsOf(d.pf)
  const symKey = [...new Set([...hold.map((h) => h.symbol), String(d.pf.benchmark ?? ''), String(d.ov.ticker ?? '')].filter(Boolean))].sort().join(',')
  const hb = useAsync<Bounds>(d.mode === 'portfolio' && symKey ? `bounds:${symKey}` : null, () => cached(`bounds:${symKey}`, () => api.bounds(symKey.split(','))))

  const req = useMemo(() => buildAdvancedRequest(d), [d])
  const reqKey = JSON.stringify(req)

  // live preview, debounced; the newest request wins
  const [pv, setPv] = useState<{ key: string; opt: OptPreview | null; pf: PfPreview | null; error: string | null; status: number } | null>(null)
  const ctl = useRef<AbortController | null>(null)
  useEffect(() => {
    const h = setTimeout(() => {
      ctl.current?.abort()
      const c = new AbortController()
      ctl.current = c
      api.preview(req, c.signal).then(
        (r) => setPv(r.kind === 'options' ? { key: reqKey, opt: r.p, pf: null, error: null, status: 200 } : { key: reqKey, opt: r.p.overlay, pf: r.p, error: null, status: 200 }),
        (e: Error) => e.name !== 'AbortError' && setPv({ key: reqKey, opt: null, pf: null, error: e.message, status: e instanceof ApiError ? e.status : 0 }),
      )
    }, 500)
    return () => clearTimeout(h)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reqKey])
  const stale = !pv || pv.key !== reqKey

  // running
  const [running, setRunning] = useState<{ t0: number; ctl: AbortController } | null>(null)
  const [elapsed, setElapsed] = useState(0)
  const [runErr, setRunErr] = useState<{ msg: string; status: number; key: string } | null>(null)
  const busy = useRef(false)
  useEffect(() => {
    if (!running) return
    const t = setInterval(() => setElapsed(Math.floor((Date.now() - running.t0) / 1000)), 500)
    return () => clearInterval(t)
  }, [running])
  const label = d.label.trim() || autoLabel(d)
  const run = async () => {
    if (busy.current) return
    busy.current = true
    const c = new AbortController()
    let timedOut = false
    const timer = setTimeout(() => {
      timedOut = true
      c.abort()
    }, RUN_LIMIT_MS)
    setRunErr(null)
    setElapsed(0)
    setRunning({ t0: Date.now(), ctl: c })
    try {
      const r = await api.backtestAbortable(req, label, c.signal)
      for (const k of ['runs', 'goals', 'landing', 'compare:']) dropCache(k)
      navigate(`/app/run/${r.id}?lens=answer`)
    } catch (e) {
      const er = e as Error
      const msg =
        er.name === 'AbortError'
          ? timedOut
            ? `No answer after ${RUN_LIMIT_MS / 60000} minutes, so the page stopped waiting. The server may still finish and save it: check Runs in a minute.`
            : 'Stopped waiting. The server may still finish this backtest and save it under Runs.'
          : er.message
      setRunErr({ msg, status: e instanceof ApiError ? e.status : 0, key: reqKey })
    } finally {
      clearTimeout(timer)
      busy.current = false
      setRunning(null)
    }
  }

  // server validation messages (a preview or run 400), assigned to the card that owns them
  const detail = runErr?.status === 400 && runErr.key === reqKey ? runErr.msg : !stale && pv?.status === 400 ? pv.error : null
  const problems = detail ? splitProblems(detail) : []
  const owners = useMemo(() => {
    const fo = meta.fields.options
    const fp = meta.fields.portfolio
    const o: { id: string; words: string[] }[] = []
    if (d.mode === 'options') {
      o.push({ id: 'options:where', words: [...wordsOf(['ticker', 'start', 'end', 'capital'], fo), 'underlying', 'date', 'ticker'] })
      for (const g of meta.fields.groups) if (g.builder !== false) o.push({ id: `options:${g.id}`, words: wordsOf(groupKeys(g, fo), fo) })
    } else {
      o.push({ id: 'pf:holdings', words: ['holdings', 'holding', 'weights', 'weight', 'symbol'] })
      o.push({ id: 'pf:where', words: [...wordsOf(['start', 'end', 'capital', 'benchmark'], fp), 'date'] })
      for (const g of meta.fields.pf_groups) o.push({ id: `portfolio:${g.id}`, words: wordsOf(groupKeys(g, fp), fp) })
      if (d.overlayOn) {
        o.push({ id: 'pf:overlay', words: ['overlay', ...wordsOf(['cc_underlyings', 'put_underlyings', 'put_assigned', 'put_buy_holdings', 'bp_split'], fo)] })
        for (const g of meta.fields.groups) if (g.builder !== false) o.push({ id: `overlay:${g.id}`, words: wordsOf(groupKeys(g, fo), fo) })
      }
    }
    return o
  }, [meta, d.mode, d.overlayOn])
  const byOwner = new Map<string, string[]>()
  const loose: string[] = []
  for (const p of problems) {
    const o = ownerOf(p, owners)
    if (o) byOwner.set(o, [...(byOwner.get(o) ?? []), p])
    else loose.push(p)
  }

  // which groups are open; a group with a problem opens
  const [open, setOpen] = useState<Record<string, boolean>>({ 'options:strategy': true, 'overlay:strategy': true, 'options:strikes': true })
  const problemKey = [...byOwner.keys()].join('|')
  useEffect(() => {
    if (!problemKey) return
    setOpen((o) => {
      const n = { ...o }
      for (const k of problemKey.split('|')) n[k] = true
      return n
    })
  }, [problemKey])
  const toggle = (id: string) => setOpen((o) => ({ ...o, [id]: !o[id] }))

  const env: BuilderEnv = { meta, bounds, holdings: hold }

  const groupCards = (b: Binding, scope: 'options' | 'overlay', skip: Set<string>) =>
    meta.fields.groups
      .filter((g) => g.builder !== false)
      .map((g) => (
        <GroupCard
          key={`${scope}:${g.id}`}
          g={g}
          fields={meta.fields.options}
          b={b}
          overrides={OPTION_OVERRIDES}
          skip={skip}
          open={!!open[`${scope}:${g.id}`]}
          onToggle={() => toggle(`${scope}:${g.id}`)}
          problems={byOwner.get(`${scope}:${g.id}`) ?? []}
          summary={groupSummary(g, meta.fields.options, b, skip)}
        />
      ))

  const applyPreset = (v: string) => {
    if (!v) return
    const [kind, idx] = v.split(':')
    const i = Number(idx)
    const blank = blankDraft(meta, bounds)
    if (kind === 'o') {
      const p = meta.presets[i]
      const cfg = { ...meta.defaults, ...p.config, end: last }
      setD({ ...blank, mode: 'options', opt: cfg, label: '', source: p.name })
    } else if (kind === 'p') {
      const p = meta.portfolio.presets[i]
      setD({
        ...blank,
        mode: 'portfolio',
        pf: { ...meta.portfolio.defaults, ...p.portfolio, end: last },
        ov: p.options ? { ...meta.defaults, ...p.options } : blank.ov,
        overlayOn: !!p.options,
        label: '',
        source: p.name,
      })
    } else if (kind === 'r') navigate(`/app/advanced?from=${encodeURIComponent(v.slice(2))}`)
  }

  return (
    <EnvCtx.Provider value={env}>
      <div className="grid gap-4">
        <Card>
          <div className="grid gap-4 md:grid-cols-[1fr_1fr]">
            <div>
              <Label>What to test</Label>
              <Segmented
                name="mode"
                label="What to test"
                value={d.mode}
                onChange={(v) => setD((x) => ({ ...x, mode: (v as Mode) ?? 'options' }))}
                choices={[
                  { value: 'options', label: 'Options on one ticker' },
                  { value: 'portfolio', label: 'Portfolio (+ options overlay)' },
                ]}
              />
            </div>
            <StartFrom onPick={applyPreset} meta={meta} />
          </div>
          {d.source && (
            <p className="mt-3 text-sm text-muted">
              Started from <b className="text-ink">{d.source}</b>.{' '}
              {initial.source === d.source && d.source && /^\d{8}-/.test(d.source) && (
                <Link to={`/app/run/${d.source}?lens=answer`} className="inline-block py-2 text-accent-ink underline underline-offset-2">
                  Back to that run
                </Link>
              )}
            </p>
          )}
        </Card>

        <div className="grid items-start gap-4 lg:grid-cols-[1fr_minmax(0,25rem)]">
          <div className="grid gap-3">
            {d.mode === 'options' ? (
              <>
                <OptionsWhere d={d} setOpt={setOpt} meta={meta} bounds={bounds} tk={tk} problems={byOwner.get('options:where') ?? []} />
                {groupCards(optB, 'options', OPT_SKIP)}
              </>
            ) : (
              <>
                <HoldingsCard pf={d.pf} setPf={setPf} hb={hb.data} problems={byOwner.get('pf:holdings') ?? []} />
                <PfWhere pf={d.pf} setPf={setPf} meta={meta} bounds={bounds} hb={hb.data} problems={byOwner.get('pf:where') ?? []} />
                {meta.fields.pf_groups.map((g) => (
                  <GroupCard
                    key={`portfolio:${g.id}`}
                    g={g}
                    fields={meta.fields.portfolio}
                    b={pfB}
                    overrides={PF_OVERRIDES}
                    skip={PF_SKIP}
                    open={!!open[`portfolio:${g.id}`]}
                    onToggle={() => toggle(`portfolio:${g.id}`)}
                    problems={byOwner.get(`portfolio:${g.id}`) ?? []}
                    summary={groupSummary(g, meta.fields.portfolio, pfB, PF_SKIP)}
                  />
                ))}
                <OverlayCard d={d} setD={setD} setOv={setOv} meta={meta} hb={hb.data} problems={byOwner.get('pf:overlay') ?? []} />
                {d.overlayOn && groupCards(ovB, 'overlay', OV_SKIP)}
              </>
            )}
          </div>

          <div className="grid gap-4 self-start lg:sticky lg:top-4">
            <Card>
              <H2 sub={pv?.opt?.date || pv?.pf?.date ? `At the close of ${longDate(pv?.pf?.date ?? pv?.opt?.date)}, current marks.` : 'Live from the latest close.'}>
                Today’s trade
              </H2>
              <div aria-live="polite">
                {stale && !pv?.error && <Loading what={d.mode === 'options' && tk.loading ? `Loading ${tkSym} from the lake (a first load can take ~15 s)` : 'Pricing today’s trade'} />}
                {stale && pv?.error && <Loading what="Checking the new settings" />}
                {!stale && pv?.error && pv.status !== 400 && <ErrorBox error={pv.error} />}
                {!stale && pv?.status === 400 && <p className="text-sm text-loss">The server rejected these settings; see the messages below.</p>}
                {!stale && pv && !pv.error && (d.mode === 'options' ? <OptTrade p={pv.opt} ticker={tkSym} /> : <PfTrade p={pv.pf!} overlayOn={d.overlayOn} />)}
              </div>
            </Card>

            {problems.length > 0 && (
              <div role="alert" className="rounded-xl border border-loss/40 bg-loss-soft p-4">
                <p className="font-semibold text-loss">Fix before running</p>
                <ul className="mt-1 grid list-disc gap-1 pl-5 text-sm text-loss">
                  {problems.map((p) => (
                    <li key={p}>{p}</li>
                  ))}
                </ul>
                {loose.length < problems.length && <p className="mt-2 text-xs text-loss">The cards they belong to are marked and open.</p>}
              </div>
            )}

            <Card>
              <label htmlFor="run-label" className="mb-1 block text-sm font-semibold">
                Name this run
              </label>
              <input
                id="run-label"
                value={d.label}
                placeholder={autoLabel(d)}
                onChange={(e) => setD((x) => ({ ...x, label: e.target.value }))}
                className="block min-h-11 w-full rounded-lg border border-rule px-3 text-[15px] placeholder:text-muted"
              />
              <div className="mt-3 grid gap-2">
                <Button onClick={run} disabled={!!running || problems.length > 0} aria-busy={!!running}>
                  {running ? `Running… ${elapsed} s` : 'Run the backtest'}
                </Button>
                {running && (
                  <>
                    <p className="text-xs text-muted" role="status">
                      Simulating every session from {longDate(String(d.mode === 'options' ? d.opt.start : d.pf.start))} to{' '}
                      {longDate(String(d.mode === 'options' ? d.opt.end : d.pf.end))}. Options runs take a few seconds; a portfolio over
                      ten years with an overlay on several holdings can take a minute or more.
                    </p>
                    <Button variant="secondary" onClick={() => running.ctl.abort()}>
                      Stop waiting
                    </Button>
                  </>
                )}
                {runErr && runErr.status !== 400 && <ErrorBox error={runErr.msg} />}
                <p className="text-xs text-muted">
                  Saved as “{label}”. Results are hypothetical; the run uses the lake as it is now.
                </p>
              </div>
            </Card>
          </div>
        </div>
      </div>
    </EnvCtx.Provider>
  )
}

function groupSummary(g: GroupMeta, fields: Record<string, FieldMeta>, b: Binding, skip: Set<string>): string {
  if (g.id === 'strategy') return String(b.values.structure ?? '')
  const parts: string[] = []
  for (const s of g.sections)
    for (const k of s.items) {
      if (skip.has(k) || k.startsWith('@')) continue
      const f = fields[k]
      if (!f || f.widget === 'part' || f.widget === 'custom') continue
      if (k in b.defaults && JSON.stringify(b.values[k] ?? null) !== JSON.stringify(b.defaults[k] ?? null)) parts.push(`${f.short} ${fmtValue(f, b.values[k])}`)
    }
  return parts.length ? parts.slice(0, 4).join(' · ') + (parts.length > 4 ? ` · +${parts.length - 4}` : '') : 'Defaults'
}

function StartFrom({ onPick, meta }: { onPick: (v: string) => void; meta: Meta }) {
  const runs = useAsync<RunSummary[]>('runs', () => cached('runs', api.runs))
  return (
    <div>
      <label htmlFor="start-from" className="mb-1 block text-sm font-semibold text-ink">
        Start from a preset or a saved run
      </label>
      <select
        id="start-from"
        value=""
        onChange={(e) => onPick(e.target.value)}
        className="block min-h-11 w-full rounded-lg border border-rule bg-white px-3 text-[15px]"
      >
        <option value="">Choose…</option>
        <optgroup label="Options presets">
          {meta.presets.map((p, i) => (
            <option key={p.name} value={`o:${i}`}>
              {p.name}
            </option>
          ))}
        </optgroup>
        <optgroup label="Portfolio presets">
          {meta.portfolio.presets.map((p, i) => (
            <option key={p.name} value={`p:${i}`}>
              {p.name}
            </option>
          ))}
        </optgroup>
        {runs.data && (
          <optgroup label="Recent saved runs">
            {runs.data.slice(0, 20).map((r) => (
              <option key={r.id} value={`r:${r.id}`}>
                {r.label || r.id} ({r.id.slice(0, 8)})
              </option>
            ))}
          </optgroup>
        )}
      </select>
      <p className="mt-1 text-xs text-muted">Presets end on the latest session; a saved run keeps its own dates.</p>
    </div>
  )
}

/* ------------------------------------------------------------------------------------------- options mode */

function OptionsWhere({
  d, setOpt, meta, bounds, tk, problems,
}: {
  d: Draft
  setOpt: (p: Rec) => void
  meta: Meta
  bounds: Bounds
  tk: { data: TickerInfo | null; loading: boolean; error: string | null }
  problems: string[]
}) {
  const sym = String(d.opt.ticker)
  const idx = bounds.index_tickers[sym]
  const optStart = tk.data?.options_start ?? idx?.options_start ?? bounds.options_start
  const last = tk.data?.last_date ?? lastSession(meta, bounds)
  const capF = meta.fields.options.capital
  return (
    <Card className={problems.length ? 'border-loss/50' : ''}>
      <H2 sub="Any optionable symbol in the lake, or an index (SPX).">Underlying, window and capital</H2>
      {problems.map((p) => (
        <p key={p} role="alert" className="mb-3 rounded-lg border border-loss/30 bg-loss-soft px-3 py-2 text-sm text-loss">
          {p}
        </p>
      ))}
      <div className="grid gap-4">
        <div>
          <SymbolSearch
            id="opt-ticker"
            label="Options on"
            value={sym}
            onPick={(s, hit) => {
              const os = hit?.options_start || bounds.index_tickers[s]?.options_start || bounds.options_start
              const p: Rec = { ticker: s }
              if (String(d.opt.start) < os) p.start = os
              setOpt(p)
            }}
          />
          <p className="num mt-1 text-xs text-muted" aria-live="polite">
            {tk.loading
              ? `Loading ${sym} from the lake (a first load can take ~15 s)…`
              : tk.error
                ? <span className="text-loss">{tk.error}</span>
                : tk.data
                  ? `${tk.data.ticker} last close ${money(tk.data.spot, 2)} on ${longDate(tk.data.last_date)}. Prices from ${monthYear(tk.data.first_price_date)}, options from ${monthYear(tk.data.options_start)}.`
                  : ''}
          </p>
          {idx && <p className="mt-1 text-xs text-muted">{idx.note}</p>}
        </div>
        <DateRange
          idPrefix="opt"
          start={String(d.opt.start)}
          end={String(d.opt.end)}
          min={optStart}
          max={last}
          onChange={(s, e) => setOpt({ start: s, end: e })}
          quick={[
            { label: 'All option history', start: optStart },
            { label: 'Last 2 years', start: addYears(last, -2) },
            { label: 'Last 12 months', start: addYears(last, -1) },
          ]}
        />
        <div className="max-w-[16rem]">
          <Label htmlFor="opt-capital">Starting capital</Label>
          <NumInput id="opt-capital" f={capF} value={d.opt.capital as number} onChange={(v) => setOpt({ capital: v })} />
        </div>
        {sym === 'SPX' && !isBox(d.opt.structure) && (
          <Note tone="warn">One naked SPX contract needs about $120,000 to $140,000 of Reg-T requirement, so small accounts size to 0 contracts.</Note>
        )}
      </div>
    </Card>
  )
}

function OptTrade({ p, ticker }: { p: OptPreview | null; ticker: string }) {
  if (!p) return <p className="text-sm text-muted">No options in this plan.</p>
  if (!p.ok) return <Note tone="warn">No trade qualifies today: {p.reason}</Note>
  const credit = p.credit ?? 0
  const blocks = p.regime?.blocks ?? []
  return (
    <div className="num text-[15px]">
      <ul className="grid gap-1.5">
        {(p.legs ?? []).map((l) => (
          <li key={`${l.contract}-${l.side}`} className="flex flex-wrap justify-between gap-x-2">
            <span>
              <b className={l.side < 0 ? 'text-loss' : 'text-gain'}>{l.side < 0 ? 'Sell' : 'Buy'}</b> {Math.abs(l.side) > 1 ? `${Math.abs(l.side)}× ` : ''}
              {ticker} {num(l.strike, l.strike % 1 ? 2 : 0)} {l.kind === 'P' ? 'put' : 'call'}
              {l.expiration && l.expiration !== p.expiration ? ` ${longDate(l.expiration)}` : ''}
            </span>
            <span className="text-sm text-muted">
              {money(l.price, 2)}
              {l.delta !== null && l.delta !== undefined ? ` · Δ ${num(Math.abs(l.delta), 2)}` : ''}
              {l.volume !== null && l.volume !== undefined ? ` · vol ${int(l.volume)}` : ''}
            </span>
          </li>
        ))}
      </ul>
      <p className="mt-1 text-sm text-muted">
        Expires {longDate(p.expiration)} ({p.dte} days). {ticker} at {money(p.spot, 2)}.
      </p>
      <dl className="mt-3 grid grid-cols-2 gap-2">
        <Cell k={credit >= 0 ? 'Credit per share' : 'Debit per share'} v={money(Math.abs(credit), 2)} />
        <Cell k="Contracts at the start" v={int(p.contracts_at_start ?? 0)} />
        <Cell k="Max gain / contract" v={p.max_profit === null ? 'unlimited' : money(p.max_profit)} tone="gain" />
        <Cell k="Max loss / contract" v={p.max_loss === null ? 'unlimited' : money(p.max_loss)} tone="loss" />
        <Cell k="Requirement / contract" v={money(p.margin_per_contract ?? null)} />
        <Cell k="Chance of profit" v={pct(p.pop ?? null, 0)} />
      </dl>
      {!!p.breakevens?.length && <p className="mt-2 text-sm text-muted">Breakeven at expiry: {p.breakevens.map((b) => money(b, 2)).join(' and ')}.</p>}
      {p.pricing_note && <p className="mt-2 text-xs text-muted">{p.pricing_note}</p>}
      {p.regime && (
        <p className="mt-2 text-xs text-muted">
          Today: VIX {num(p.regime.vix ?? null, 1)}
          {p.regime.iv_rank !== null && p.regime.iv_rank !== undefined ? `, IV rank ${num(p.regime.iv_rank, 0)}` : ', no IV rank'}.
        </p>
      )}
      {blocks.length > 0 && (
        <div className="mt-2">
          <Note tone="warn">
            <span className="text-warn">
              Your filters would skip an entry today: {blocks.map((b) => b.reason).join('; ')}.
            </span>
          </Note>
        </div>
      )}
      {(p.contracts_at_start ?? 0) === 0 && <p className="mt-2 text-sm text-warn">At this capital and sizing the plan opens 0 contracts today.</p>}
    </div>
  )
}

function Cell({ k, v, tone }: { k: string; v: string; tone?: 'gain' | 'loss' }) {
  return (
    <div className="rounded-lg bg-soft p-2.5">
      <dt className="text-xs text-muted">{k}</dt>
      <dd className={`font-semibold ${tone === 'gain' ? 'text-gain' : tone === 'loss' ? 'text-loss' : ''}`}>{v}</dd>
    </div>
  )
}

/* ------------------------------------------------------------------------------------------- portfolio mode */

function HoldingsCard({ pf, setPf, hb, problems }: { pf: Rec; setPf: (p: Rec) => void; hb: Bounds | null; problems: string[] }) {
  const h = holdingsOf(pf)
  const sum = h.reduce((s, x) => s + (x.weight || 0), 0)
  const set = (i: number, p: Partial<{ symbol: string; weight: number }>) => setPf({ holdings: h.map((x, j) => (j === i ? { ...x, ...p } : x)) })
  const wf: FieldMeta = { label: 'Weight', short: 'weight', widget: 'number', min: 0, max: 1, step: 0.01, scale: 100, suffix: '%', hardMin: 0, hardMax: 2 }
  return (
    <Card className={problems.length ? 'border-loss/50' : ''}>
      <H2 sub="Target weights of equity; what is left stays in cash. Stocks and ETFs from 2016.">Holdings</H2>
      {problems.map((p) => (
        <p key={p} role="alert" className="mb-3 rounded-lg border border-loss/30 bg-loss-soft px-3 py-2 text-sm text-loss">
          {p}
        </p>
      ))}
      <ul className="grid gap-3">
        {h.map((x, i) => {
          const sb = hb?.symbols[x.symbol]
          return (
            <li key={i} className="rounded-lg border border-rule p-3">
              <div className="grid grid-cols-[1fr_7.5rem_auto] items-end gap-2">
                <SymbolSearch id={`hold-${i}`} label={`Holding ${i + 1} symbol`} value={x.symbol} onPick={(s) => set(i, { symbol: s })} indexes={false} />
                <div>
                  <label htmlFor={`hold-w-${i}`} className="mb-1 block text-sm font-semibold text-ink">
                    Weight
                  </label>
                  <NumInput id={`hold-w-${i}`} f={wf} value={x.weight} onChange={(v) => set(i, { weight: v })} />
                </div>
                <button
                  type="button"
                  onClick={() => setPf({ holdings: h.filter((_, j) => j !== i) })}
                  className="inline-flex h-11 w-11 items-center justify-center rounded-lg border border-rule text-muted hover:border-loss hover:text-loss"
                  aria-label={`Remove ${x.symbol}`}
                >
                  <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden>
                    <path d="M4 4l8 8M12 4l-8 8" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
                  </svg>
                </button>
              </div>
              {sb && <p className={`num mt-1 text-xs ${!sb.known || !sb.first_price_date ? 'text-loss' : sb.delisted_on || (sb.first_price_date ?? '') > String(pf.start) ? 'text-warn' : 'text-muted'}`}>{boundsText(sb, String(pf.start))}</p>}
            </li>
          )
        })}
      </ul>
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <Button variant="secondary" onClick={() => setPf({ holdings: [...h, { symbol: '', weight: Math.max(0, Number((1 - sum).toFixed(4))) }] })}>
          Add a holding
        </Button>
        {h.length > 1 && (
          <Button variant="ghost" onClick={() => setPf({ holdings: h.map((x) => ({ ...x, weight: Number((1 / h.length).toFixed(6)) })) })}>
            Equal weights
          </Button>
        )}
        <span className={`num ml-auto text-sm ${sum > 1.0000001 ? 'font-semibold text-loss' : 'text-muted'}`}>
          Total {pct(sum, 1)}
          {sum < 0.9995 ? ` · cash ${pct(1 - sum, 1)}` : ''}
        </span>
      </div>
    </Card>
  )
}

function boundsText(sb: import('../lib/types').SymbolBounds, start: string): string {
  if (!sb.known) return `${sb.symbol} is not in the lake.`
  if (!sb.first_price_date) return `${sb.symbol}: no stock prices in the lake (an index cannot be held).`
  const parts = [`${sb.name ?? sb.symbol}: prices ${longDate(sb.first_price_date)} to ${longDate(sb.last_price_date)}`]
  if (sb.delisted_on) parts.push(`delisted ${longDate(sb.delisted_on)}, then sold into cash`)
  if (sb.first_price_date > start) parts.push('bought on its first priced session')
  if (!sb.has_options) parts.push('no options')
  return parts.join('; ') + '.'
}

function PfWhere({ pf, setPf, meta, bounds, hb, problems }: { pf: Rec; setPf: (p: Rec) => void; meta: Meta; bounds: Bounds; hb: Bounds | null; problems: string[] }) {
  const last = lastSession(meta, bounds)
  const min = bounds.stock_start ?? String(meta.portfolio.defaults.start)
  const capF = meta.fields.portfolio.capital
  const bench = String(pf.benchmark ?? 'SPY')
  const bb = hb?.symbols[bench]
  return (
    <Card className={problems.length ? 'border-loss/50' : ''}>
      <H2 sub={`Stock prices from ${longDate(min)}; option data (the overlay) from ${longDate(bounds.options_start)}.`}>Window, capital and benchmark</H2>
      {problems.map((p) => (
        <p key={p} role="alert" className="mb-3 rounded-lg border border-loss/30 bg-loss-soft px-3 py-2 text-sm text-loss">
          {p}
        </p>
      ))}
      <div className="grid gap-4">
        <DateRange
          idPrefix="pf"
          start={String(pf.start)}
          end={String(pf.end)}
          min={min}
          max={last}
          onChange={(s, e) => setPf({ start: s, end: e })}
          quick={[
            { label: 'Since 2016', start: min },
            { label: 'Option history', start: bounds.options_start },
            { label: 'Last 5 years', start: addYears(last, -5) },
          ]}
        >
          {String(pf.start) < bounds.options_start && (
            <p className="mt-1 text-xs text-muted">Before {longDate(bounds.options_start)} the account holds stock and cash only; an overlay starts trading then.</p>
          )}
        </DateRange>
        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <Label htmlFor="pf-capital">Starting capital</Label>
            <NumInput id="pf-capital" f={capF} value={pf.capital as number} onChange={(v) => setPf({ capital: v })} />
          </div>
          <div>
            <SymbolSearch id="pf-bench" label="Benchmark (total return)" value={bench} onPick={(s) => setPf({ benchmark: s })} indexes={false} />
            {bb && !bb.known && <p className="mt-1 text-xs text-loss">{bench} is not in the lake.</p>}
          </div>
        </div>
      </div>
    </Card>
  )
}

function OverlayCard({
  d, setD, setOv, meta, hb, problems,
}: {
  d: Draft
  setD: (fn: (x: Draft) => Draft) => void
  setOv: (p: Rec) => void
  meta: Meta
  hb: Bounds | null
  problems: string[]
}) {
  const ov = d.ov
  const st = meta.structures.find((s) => s.name === ov.structure)
  const held = holdingsOf(d.pf).map((h) => h.symbol).filter(Boolean)
  const covered = !!st?.portfolio_only
  const putScope = (ov.put_underlyings ?? 'none') as string | string[]
  const multiPut = ov.structure === 'Short put' && putScope !== 'none'
  const ob = hb?.symbols[String(ov.ticker)]
  return (
    <Card className={problems.length ? 'border-loss/50' : ''}>
      <H2 sub={`Same margin account: sizing uses the margin excess the shares leave. Trades from ${longDate(meta.options_start)} (SPX from ${longDate(meta.index_tickers?.SPX?.options_start)}).`}>
        Options overlay
      </H2>
      {problems.map((p) => (
        <p key={p} role="alert" className="mb-3 rounded-lg border border-loss/30 bg-loss-soft px-3 py-2 text-sm text-loss">
          {p}
        </p>
      ))}
      <Switch
        id="overlay-on"
        checked={d.overlayOn}
        label="Add an options overlay"
        hint="Covered calls, collars, puts on the holdings, or any structure on any ticker"
        onChange={(on) =>
          setD((x) => ({
            ...x,
            overlayOn: on,
            ov: on && held.length && !held.includes(String(x.ov.ticker)) ? { ...x.ov, ticker: held[0] } : x.ov,
          }))
        }
      />
      {d.overlayOn && (
        <div className="mt-4 grid gap-4">
          {String(d.pf.margin_model) === 'cash' && (
            <Note tone="warn">A cash account allows no naked options: only cash-secured puts, defined-risk spreads and covered calls trade.</Note>
          )}
          {String(d.pf.end) < meta.options_start && <Note tone="warn">The window ends before option data starts, so the overlay never trades.</Note>}
          <p className="text-sm text-muted">
            Structure: <b className="text-ink">{String(ov.structure)}</b> (change it in the overlay’s Strategy card below).
          </p>
          {covered ? (
            <CoveredScope ov={ov} setOv={setOv} held={held} />
          ) : (
            <>
              {ov.structure === 'Short put' && <PutScope ov={ov} setOv={setOv} held={held} />}
              {!multiPut && (
                <div>
                  <SymbolSearch id="ov-ticker" label="Options on" value={String(ov.ticker)} onPick={(s) => setOv({ ticker: s })} />
                  {ob && <p className="num mt-1 text-xs text-muted">{ob.known ? (ob.kind === 'index' ? ob.note : `${ob.name ?? ob.symbol}: options from ${longDate(ob.options_start)}.`) : `${ob.symbol} is not in the lake.`}</p>}
                </div>
              )}
            </>
          )}
        </div>
      )}
    </Card>
  )
}

function CoveredScope({ ov, setOv, held }: { ov: Rec; setOv: (p: Rec) => void; held: string[] }) {
  const cur = ov.cc_underlyings ?? 'all'
  const list = Array.isArray(cur) ? (cur as string[]) : held
  return (
    <div>
      <Label hint="One call per 100 shares held; each holding uses its own chain.">Write calls on</Label>
      <Segmented
        name="cc-scope"
        label="Write calls on"
        value={Array.isArray(cur) ? 'some' : 'all'}
        onChange={(v) => setOv({ cc_underlyings: v === 'all' ? 'all' : [...held] })}
        choices={[
          { value: 'all', label: 'Every holding' },
          { value: 'some', label: 'Choose holdings' },
        ]}
      />
      {Array.isArray(cur) && (
        <div className="mt-2 flex flex-wrap gap-1.5" role="group" aria-label="Holdings to write calls on">
          {held.map((s) => {
            const on = list.includes(s)
            return (
              <label key={s} className={`inline-flex min-h-11 cursor-pointer items-center gap-2 rounded-lg border px-3 text-sm font-semibold ${on ? 'border-accent bg-accent-soft text-accent-ink' : 'border-rule'}`}>
                <input type="checkbox" className="h-4 w-4 accent-accent" checked={on} onChange={(e) => setOv({ cc_underlyings: e.target.checked ? [...list, s] : list.filter((x) => x !== s) })} />
                {s}
              </label>
            )
          })}
        </div>
      )}
    </div>
  )
}

function PutScope({ ov, setOv, held }: { ov: Rec; setOv: (p: Rec) => void; held: string[] }) {
  const multi = (ov.put_underlyings ?? 'none') !== 'none'
  const hold = ov.put_assigned === 'hold'
  return (
    <div className="grid gap-3">
      <div>
        <Label hint="Each holding gets its own chain, delta pick and size">Sell puts on</Label>
        <Segmented
          name="put-scope"
          label="Sell puts on"
          value={multi ? 'holdings' : 'ticker'}
          onChange={(v) => setOv(v === 'holdings' ? { put_underlyings: 'all' } : { put_underlyings: 'none', put_buy_holdings: true })}
          choices={[
            { value: 'ticker', label: 'One ticker' },
            { value: 'holdings', label: 'Every holding' },
          ]}
        />
      </div>
      {multi && !held.length && <Note tone="warn">Puts on the holdings need holdings: add some above.</Note>}
      <Switch
        id="put-hold"
        checked={hold}
        label="Take assignment"
        hint="In the money at expiry: 100 shares per contract bought at the strike and held (holds to expiry)"
        onChange={(v) => setOv(v ? { put_assigned: 'hold', exit_sessions_before_expiry: 0 } : { put_assigned: 'cash' })}
      />
      {multi && (
        <>
          <Switch
            id="put-cash"
            checked={!(ov.put_buy_holdings ?? true)}
            label="Start in cash"
            hint="Holdings only name the put universe: no stock bought up front, never rebalanced"
            onChange={(v) => setOv({ put_buy_holdings: !v })}
          />
          <div>
            <Label hint="How the buying power share is split across the holdings">Split buying power</Label>
            <Segmented
              name="bp-split"
              label="Split buying power"
              value={String(ov.bp_split ?? 'none')}
              onChange={(v) => setOv({ bp_split: v })}
              choices={[
                { value: 'none', label: 'Full each' },
                { value: 'equal', label: 'Equal' },
                { value: 'weight', label: 'By weight' },
              ]}
            />
          </div>
        </>
      )}
      {hold && !multi && !held.includes(String(ov.ticker)) && (
        <Note tone="warn">Assigned shares go into a holding: add {String(ov.ticker)} to the holdings or sell puts on every holding.</Note>
      )}
    </div>
  )
}

function PfTrade({ p, overlayOn }: { p: PfPreview; overlayOn: boolean }) {
  const byH = p.overlay_by_holding ?? []
  return (
    <div className="num text-[15px]">
      <table className="w-full text-sm">
        <caption className="sr-only">Holdings bought at the starting capital today</caption>
        <thead>
          <tr className="text-left text-xs text-muted">
            <th className="py-1 font-semibold">Holding</th>
            <th className="py-1 text-right font-semibold">Shares</th>
            <th className="py-1 text-right font-semibold">Value</th>
          </tr>
        </thead>
        <tbody>
          {p.holdings.map((h) => (
            <tr key={h.symbol} className="border-t border-rule">
              <td className="py-1.5">
                <b>{h.symbol}</b> <span className="text-xs text-muted">{pct(h.weight, 0)} at {money(h.price, 2)}</span>
              </td>
              <td className="py-1.5 text-right">{num(h.shares, 1)}</td>
              <td className="py-1.5 text-right">{money(h.value)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <dl className="mt-3 grid grid-cols-2 gap-2">
        <Cell k="Stock value" v={money(p.stock_value)} />
        <Cell k={p.cash < 0 ? 'Margin loan' : 'Cash'} v={money(Math.abs(p.cash))} />
        <Cell k="Margin excess" v={money(p.buying_power_excess)} />
        <Cell k="Stock initial requirement" v={money(p.requirement?.stock_initial ?? null)} />
      </dl>
      {overlayOn && (
        <div className="mt-4 border-t border-rule pt-3">
          <p className="mb-2 text-sm font-semibold">Overlay{p.overlay_symbol ? ` on ${p.overlay_symbol}` : ''}</p>
          <OptTrade p={p.overlay} ticker={p.overlay_symbol ?? ''} />
          {byH.length > 1 && (
            <table className="mt-3 w-full text-sm">
              <caption className="sr-only">Overlay by holding</caption>
              <thead>
                <tr className="text-left text-xs text-muted">
                  <th className="py-1 font-semibold">Holding</th>
                  <th className="py-1 text-right font-semibold">Contracts</th>
                  <th className="py-1 text-right font-semibold">Strike</th>
                  <th className="py-1 text-right font-semibold">Premium</th>
                </tr>
              </thead>
              <tbody>
                {byH.map((r) => (
                  <tr key={r.symbol} className="border-t border-rule">
                    <td className="py-1.5">
                      <b>{r.symbol}</b>
                      {!r.ok && r.reason && <span className="block text-xs text-warn">{r.reason}</span>}
                    </td>
                    <td className="py-1.5 text-right">{r.contracts}</td>
                    <td className="py-1.5 text-right">{r.ok ? money(r.strike ?? null, 0) : '—'}</td>
                    <td className="py-1.5 text-right">{r.ok ? money(r.premium ?? null) : '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      )}
      {!!p.warnings?.length && (
        <ul className="mt-3 grid gap-1 text-xs text-warn">
          {p.warnings.map((w) => (
            <li key={w}>{w}</li>
          ))}
        </ul>
      )}
      <div className="mt-3">
        <Hypo />
      </div>
    </div>
  )
}
