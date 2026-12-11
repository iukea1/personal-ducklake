import { useEffect, useMemo, useState } from 'react'
import { ApiError, req } from '../../api'
import { longDate, money, num, pct, shortDate, signClass, smoney } from '../../lib/format'
import { useIsPhone } from '../EChart'
import { Banner, Button, Card, CardHeader, Chip, cx, Icon, Select, Skeleton, Spinner, Tile } from '../ui'
import { useJournalFocus } from './focus'

/* The audit journal of a saved run (optlab/journal.py; GET /api/runs/{id}/journal, /account, /journal.csv):
   a day-by-day timeline of every economic action, the day's account strip, and the evidence behind each row. */

type Src = { table: string; key: Record<string, unknown>; field?: string; value?: unknown; lake_snapshot?: number | null } & Record<string, unknown>
export type JRow = {
  date: string
  seq: number
  kind: string
  symbol: string | null
  contract: string | null
  pid: number | null
  leg: string | null
  action: string | null
  qty: number | null
  price: number | null
  ref_price: number | null
  rule: string | null
  cash_delta: number
  reason: string | null
  detail: string | null
  evidence: Record<string, unknown> | null
  source: Src | null
}
type Mark = { pid: number; symbol: string; contract: string; side: number; qty: number; mark: number; how: string; bar_date: string | null; value: number }
type Acct = {
  date: string
  cash: number
  equity: number
  options_value: number
  options_value_legs?: number
  stock_value: number | null
  money_market?: number | null
  loan: number
  bp_used: number
  bp_available: number
  entry_room: number
  options_margin: number
  stock_initial_requirement: number
  stock_maintenance_requirement: number
  cover_credit: number
  open: number
  gross_leverage?: number | null
  interest_cum?: number | null
  cash_flow: number
  cash_residual: number
  n_rows: number
  marks?: Mark[]
}
type Summary = {
  rows: number
  days: number
  cash_residual_max: number
  cash_residual_cum: number
  equity_residual_max: number
  trade_pnl_residual_max: number
  trades_checked: number
  option_adj_rows: number
  ok: boolean
  lake_snapshot?: number | null
  by_kind?: Record<string, number>
}
type JournalPage = { total: number; rows: JRow[]; kinds: string[]; symbols: string[]; dates?: string[] }

const enc = encodeURIComponent

const KIND: Record<string, { label: string; tone: string }> = {
  option_open: { label: 'Open', tone: 'bg-accent-soft text-accent' },
  option_close: { label: 'Close', tone: 'bg-accent-soft text-accent' },
  option_settle: { label: 'Expiry', tone: 'bg-accent-soft text-accent' },
  option_assigned: { label: 'Assigned', tone: 'bg-warn/15 text-warn' },
  option_adj: { label: 'Fill adj.', tone: 'bg-warn/15 text-warn' },
  option_fee: { label: 'Fee', tone: 'bg-raised text-muted' },
  stock_buy: { label: 'Buy', tone: 'bg-pos/15 text-pos' },
  stock_sell: { label: 'Sell', tone: 'bg-neg-soft text-neg' },
  stock_cost: { label: 'Cost', tone: 'bg-raised text-muted' },
  dividend: { label: 'Dividend', tone: 'bg-pos/15 text-pos' },
  interest: { label: 'Interest', tone: 'bg-raised text-fg' },
  decision: { label: 'Decision', tone: 'bg-panel-2 text-muted ring-1 ring-line' },
}

const FILTERS: { id: string; label: string; kind: string | null }[] = [
  { id: 'all', label: 'All', kind: null },
  { id: 'option', label: 'Options', kind: 'option' },
  { id: 'stock', label: 'Stock', kind: 'stock' },
  { id: 'income', label: 'Dividends & interest', kind: 'dividend,interest' },
  { id: 'fees', label: 'Fees & costs', kind: 'option_fee,stock_cost' },
  { id: 'decision', label: 'Decisions', kind: 'decision' },
  { id: 'cash', label: 'Cash moves only', kind: 'option,stock,dividend,interest' },
]

export function journalUrl(id: string, q: Record<string, string | number | boolean | null | undefined>, csv = false) {
  const qs = Object.entries(q)
    .filter(([, v]) => v !== null && v !== undefined && v !== '')
    .map(([k, v]) => `${k}=${enc(String(v))}`)
    .join('&')
  return `/api/runs/${enc(id)}/journal${csv ? '.csv' : ''}${qs ? `?${qs}` : ''}`
}

function KindBadge({ r }: { r: JRow }) {
  const k = KIND[r.kind] ?? { label: r.kind, tone: 'bg-raised text-muted' }
  return (
    <span className={cx('inline-flex shrink-0 items-center rounded px-1.5 py-px text-[11px] font-medium whitespace-nowrap', k.tone)}>
      {r.kind === 'decision' ? r.reason ?? k.label : k.label}
    </span>
  )
}

function what(r: JRow): string {
  if (r.kind === 'decision') return r.detail ?? ''
  if (r.kind.startsWith('option_') && r.contract) return `${r.action ?? ''} ${r.contract}${r.leg ? ` (${r.leg})` : ''}`.trim()
  if (r.kind === 'stock_buy' || r.kind === 'stock_sell') return `${r.symbol ?? ''} · ${r.reason ?? ''}`
  return [r.symbol, r.reason].filter(Boolean).join(' · ')
}

function qtyText(r: JRow): string {
  if (r.qty === null || r.qty === undefined || r.kind === 'decision' || r.kind === 'interest') return ''
  if (r.kind.startsWith('option_')) return `${num(r.qty, 0)}`
  return num(r.qty, r.qty >= 1000 ? 0 : 2)
}

function priceText(r: JRow): string {
  if (r.price === null || r.price === undefined || r.kind === 'decision' || r.kind === 'option_fee' || r.kind === 'stock_cost') return ''
  if (r.kind === 'interest') return pct(r.price, 3)
  return num(r.price, r.price < 10 ? 4 : 2)
}

export function JournalTab({ run }: { run: { id: string; kind?: string; journal_summary?: Summary | null } }) {
  const id = run.id
  const phone = useIsPhone()
  const focus = useJournalFocus((s) => s.focus)
  const clearFocus = useJournalFocus((s) => s.set)
  const [acct, setAcct] = useState<Acct[] | null>(null)
  const [summary, setSummary] = useState<Summary | null>(run.journal_summary ?? null)
  const [err, setErr] = useState<string | null>(null)
  const [missing, setMissing] = useState(false)
  const [filter, setFilter] = useState('all')
  const [symbol, setSymbol] = useState('')
  const [pid, setPid] = useState<number | null>(focus && focus.runId === id ? focus.pid : null)
  const [date, setDate] = useState<string | null>(focus && focus.runId === id ? focus.date : null)
  const [dates, setDates] = useState<string[] | null>(null)
  const [symbols, setSymbols] = useState<string[]>([])
  const [day, setDay] = useState<{ rows: JRow[]; total: number } | null>(null)
  const [dayAcct, setDayAcct] = useState<Acct | null>(null)
  const [loadingDay, setLoadingDay] = useState(false)
  const [sel, setSel] = useState<JRow | null>(null)
  const [custom, setCustom] = useState(focus && focus.runId === id && focus.kind ? { kind: focus.kind, label: focus.label ?? focus.kind } : null) // anatomy tab
  const kind = custom ? custom.kind : (FILTERS.find((f) => f.id === filter)?.kind ?? null) // anatomy tab: custom filter

  // a focus from the Trades tab is consumed once
  useEffect(() => {
    if (focus && focus.runId === id) clearFocus(null)
  }, [focus, id, clearFocus])

  // every session's account snapshot (no marks): the strip, the date range, sessions with activity
  useEffect(() => {
    let live = true
    setAcct(null)
    setErr(null)
    setMissing(false)
    req<{ rows: Acct[]; summary: Summary | null }>('GET', `/api/runs/${enc(id)}/account`)
      .then((r) => {
        if (!live) return
        setAcct(r.rows)
        if (r.summary) setSummary(r.summary)
      })
      .catch((e: ApiError) => {
        if (!live) return
        if (e.status === 404) setMissing(true)
        else setErr(e.message)
      })
    return () => {
      live = false
    }
  }, [id])

  // sessions with a row matching the filters (prev / next with activity)
  useEffect(() => {
    if (missing) return
    let live = true
    req<JournalPage>('GET', journalUrl(id, { kind, symbol, pid, dates: true, limit: 1 }))
      .then((r) => {
        if (!live) return
        setDates(r.dates ?? [])
        setSymbols(r.symbols)
      })
      .catch((e: ApiError) => live && e.status !== 404 && setErr(e.message))
    return () => {
      live = false
    }
  }, [id, kind, symbol, pid, missing])

  // default day: the first session with activity
  useEffect(() => {
    if (!date && dates && dates.length) setDate(dates[0])
  }, [date, dates])

  // the day's rows and its account snapshot with marks
  useEffect(() => {
    if (!date || missing) return
    let live = true
    setLoadingDay(true)
    setSel(null)
    Promise.all([
      req<JournalPage>('GET', journalUrl(id, { date, kind, symbol, pid, limit: 5000 })),
      req<{ rows: Acct[] }>('GET', `/api/runs/${enc(id)}/account?start=${date}&end=${date}&marks=true`),
    ])
      .then(([j, a]) => {
        if (!live) return
        setDay({ rows: j.rows, total: j.total })
        setDayAcct(a.rows[0] ?? null)
      })
      .catch((e: ApiError) => live && setErr(e.message))
      .finally(() => live && setLoadingDay(false))
    return () => {
      live = false
    }
  }, [id, date, kind, symbol, pid, missing])

  const sessions = useMemo(() => (acct ?? []).map((a) => a.date), [acct])
  const nav = useMemo(() => {
    const ds = dates ?? []
    if (!date || !ds.length) return { prev: null as string | null, next: null as string | null, i: -1 }
    const prev = [...ds].reverse().find((d) => d < date) ?? null
    const next = ds.find((d) => d > date) ?? null
    return { prev, next, i: ds.indexOf(date) }
  }, [dates, date])

  // jump to a typed date: the session on or after it
  const jump = (d: string) => {
    if (!d) return
    const s = sessions.find((x) => x >= d) ?? sessions[sessions.length - 1]
    if (s) setDate(s)
  }

  if (missing)
    return (
      <Banner tone="info">
        This run has no audit journal: it was saved before journals existed (or with OPTLAB_JOURNAL=0). Run its config
        again to get one.
      </Banner>
    )
  if (err) return <Banner tone="error">{err}</Banner>
  if (!acct) return <Skeleton className="h-[420px]" />

  const csvUrl = journalUrl(id, { kind, symbol, pid }, true)
  const near = dates && nav.i >= 0 ? dates.slice(Math.max(0, nav.i - 6), nav.i + 7) : (dates ?? []).slice(0, 12)

  return (
    <div className="flex flex-col gap-3">
      <ReconCard summary={summary} csvUrl={csvUrl} />

      <Card className="flex flex-col gap-3 px-3 py-3 sm:px-4">
        <div className="flex flex-wrap items-center gap-2">
          <div className="flex items-center gap-1">
            <Button
              variant="subtle"
              aria-label="Previous day with activity"
              disabled={!nav.prev}
              onClick={() => nav.prev && setDate(nav.prev)}
              className="px-2.5"
            >
              <Icon name="chev" className="size-4 rotate-90" />
            </Button>
            <label className="flex h-10 items-center gap-1.5 rounded-md border border-line bg-panel-2 px-2 text-sm sm:h-9">
              <Icon name="calendar" className="size-4 text-faint" />
              <input
                type="date"
                aria-label="Jump to date"
                className="bg-transparent text-fg tabular-nums outline-none"
                value={date ?? ''}
                min={sessions[0]}
                max={sessions[sessions.length - 1]}
                onChange={(e) => jump(e.target.value)}
              />
            </label>
            <Button
              variant="subtle"
              aria-label="Next day with activity"
              disabled={!nav.next}
              onClick={() => nav.next && setDate(nav.next)}
              className="px-2.5"
            >
              <Icon name="chev" className="size-4 -rotate-90" />
            </Button>
          </div>
          <span className="text-xs text-faint tabular-nums">
            {dates ? `${dates.length.toLocaleString()} day${dates.length === 1 ? '' : 's'} with matching rows` : ''}
          </span>
          <div className="ml-auto flex items-center gap-2">
            {symbols.length > 1 && (
              <Select
                label="Symbol"
                className="w-36"
                value={symbol}
                onChange={setSymbol}
                options={[{ value: '', label: 'All symbols' }, ...symbols.map((s) => ({ value: s, label: s }))]}
              />
            )}
          </div>
        </div>
        <div className="-mx-3 flex gap-1.5 overflow-x-auto px-3 no-scrollbar sm:mx-0 sm:flex-wrap sm:px-0">
          {FILTERS.map((f) => (
            <Chip key={f.id} active={!custom && filter === f.id} onClick={() => (setFilter(f.id), setCustom(null))}>{/* anatomy tab: custom */}
              {f.label}
            </Chip>
          ))}
          {custom && ( // anatomy tab
            <Chip active onClick={() => setCustom(null)} className="border-warn">
              {custom.label} <Icon name="close" className="size-3" />
            </Chip>
          )}
          {pid !== null && (
            <Chip active onClick={() => setPid(null)} className="border-warn">
              Trade #{pid} only <Icon name="close" className="size-3" />
            </Chip>
          )}
        </div>
        {near.length > 0 && (
          <div className="-mx-3 flex gap-1 overflow-x-auto px-3 pb-0.5 no-scrollbar sm:mx-0 sm:px-0" aria-label="Days with activity">
            {near.map((d) => (
              <button
                key={d}
                type="button"
                onClick={() => setDate(d)}
                className={cx(
                  'min-h-9 shrink-0 rounded-md border px-2 text-xs tabular-nums sm:min-h-7',
                  d === date ? 'border-accent bg-accent-soft text-fg' : 'border-line bg-panel-2 text-muted hover:text-fg',
                )}
              >
                {shortDate(d)}
              </button>
            ))}
          </div>
        )}
      </Card>

      {date && <AccountStrip date={date} a={dayAcct} />}

      <div className={cx('grid gap-3', sel && !phone && 'lg:grid-cols-[minmax(0,1fr)_360px]')}>
        <Card className="min-w-0">
          <CardHeader
            title={date ? longDate(date) : 'No activity'}
            sub={day ? `${day.total} row${day.total === 1 ? '' : 's'} in execution order · click a row for its evidence` : undefined}
            right={loadingDay ? <Spinner className="size-4 text-faint" /> : null}
          />
          {!day ? (
            <div className="px-4 pb-4">
              <Skeleton className="h-40" />
            </div>
          ) : day.rows.length === 0 ? (
            <div className="px-4 pb-4 text-sm text-muted">No rows match the filters on this day.</div>
          ) : phone ? (
            <ul className="divide-y divide-line border-t border-line">
              {day.rows.map((r) => (
                <li key={r.seq}>
                  <button
                    type="button"
                    onClick={() => setSel(sel?.seq === r.seq ? null : r)}
                    className={cx('flex w-full flex-col gap-1 px-3 py-2.5 text-left', sel?.seq === r.seq && 'bg-panel-2')}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="flex min-w-0 items-center gap-1.5">
                        <span className="text-xs text-faint tabular-nums">{r.seq}</span>
                        <KindBadge r={r} />
                      </span>
                      <span className={cx('text-sm font-medium tabular-nums', signClass(r.cash_delta))}>
                        {r.cash_delta ? smoney(r.cash_delta, 2) : ''}
                      </span>
                    </div>
                    <div className="line-clamp-2 text-xs text-fg">{what(r)}</div>
                    {(qtyText(r) || priceText(r)) && (
                      <div className="text-xs text-muted tabular-nums">
                        {qtyText(r) && `${qtyText(r)} × `}
                        {priceText(r)}
                      </div>
                    )}
                  </button>
                  {sel?.seq === r.seq && (
                    <div className="border-t border-line bg-panel-2/50 px-3 py-3">
                      <Evidence r={r} onPid={setPid} />
                    </div>
                  )}
                </li>
              ))}
            </ul>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-y border-line text-left text-[11px] tracking-wide text-faint uppercase">
                    <th className="px-3 py-2 text-right font-medium">#</th>
                    <th className="px-2 py-2 font-medium">Kind</th>
                    <th className="px-2 py-2 font-medium">What</th>
                    <th className="px-2 py-2 text-right font-medium whitespace-nowrap">Qty</th>
                    <th className="px-2 py-2 text-right font-medium">Price</th>
                    <th className="px-3 py-2 text-right font-medium whitespace-nowrap">Cash Δ</th>
                  </tr>
                </thead>
                <tbody>
                  {day.rows.map((r) => (
                    <tr
                      key={r.seq}
                      onClick={() => setSel(sel?.seq === r.seq ? null : r)}
                      className={cx(
                        'cursor-pointer border-b border-line/60 align-top hover:bg-panel-2',
                        sel?.seq === r.seq && 'bg-panel-2',
                        pid !== null && r.pid === pid && 'shadow-[inset_2px_0_0_var(--color-warn)]',
                      )}
                    >
                      <td className="px-3 py-2 text-right text-xs text-faint tabular-nums">{r.seq}</td>
                      <td className="px-2 py-2">
                        <KindBadge r={r} />
                      </td>
                      <td className="w-full max-w-0 px-2 py-2">
                        <div className={cx('text-fg', r.kind === 'decision' ? 'line-clamp-2 text-xs' : 'truncate font-mono text-xs')} title={what(r)}>{what(r)}</div>
                        {r.rule && r.kind !== 'decision' && <div className="mt-0.5 truncate text-xs text-faint" title={r.rule}>{r.rule}</div>}
                      </td>
                      <td className="px-2 py-2 text-right whitespace-nowrap tabular-nums">{qtyText(r)}</td>
                      <td className="px-2 py-2 text-right whitespace-nowrap tabular-nums">{priceText(r)}</td>
                      <td className={cx('px-3 py-2 text-right font-medium whitespace-nowrap tabular-nums', signClass(r.cash_delta))}>
                        {r.cash_delta ? smoney(r.cash_delta, 2) : ''}
                      </td>
                    </tr>
                  ))}
                </tbody>
                {kind === null && !symbol && pid === null && dayAcct && (
                  <tfoot>
                    <tr className="text-xs text-muted">
                      <td colSpan={5} className="px-3 py-2 text-right">
                        Σ cash Δ (cash {money(dayAcct.cash - dayAcct.cash_flow - dayAcct.cash_residual, 2)} →{' '}
                        {money(dayAcct.cash, 2)})
                      </td>
                      <td className={cx('px-3 py-2 text-right font-semibold tabular-nums', signClass(dayAcct.cash_flow))}>
                        {smoney(dayAcct.cash_flow, 2)}
                      </td>
                    </tr>
                  </tfoot>
                )}
              </table>
            </div>
          )}
        </Card>
        {sel && !phone && (
          <Card className="h-fit min-w-0 lg:sticky lg:top-3">
            <CardHeader
              title={
                <span className="flex items-center gap-2">
                  Evidence · row {sel.seq} <KindBadge r={sel} />
                </span>
              }
              right={
                <Button variant="ghost" aria-label="Close evidence" onClick={() => setSel(null)} className="px-2">
                  <Icon name="close" />
                </Button>
              }
            />
            <div className="px-4 pb-4">
              <Evidence r={sel} onPid={setPid} />
            </div>
          </Card>
        )}
      </div>
      {dayAcct?.marks && dayAcct.marks.length > 0 && <MarksCard marks={dayAcct.marks} a={dayAcct} />}
    </div>
  )
}

function ReconCard({ summary, csvUrl }: { summary: Summary | null; csvUrl: string }) {
  return (
    <Card className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
      <div className="min-w-0">
        <div className="flex items-center gap-2 text-sm font-semibold text-fg">
          Audit journal
          {summary && (
            <span
              className={cx(
                'inline-flex items-center gap-1 rounded-full px-2 py-px text-[11px] font-medium',
                summary.ok ? 'bg-pos/15 text-pos' : 'bg-neg-soft text-neg',
              )}
            >
              <Icon name={summary.ok ? 'check' : 'warn'} className="size-3" />
              {summary.ok ? 'reconciled' : 'does not reconcile'}
            </span>
          )}
        </div>
        {summary && (
          <div className="text-xs text-muted">
            {summary.rows.toLocaleString()} rows over {summary.days.toLocaleString()} sessions · cash_t = cash_t−1 + Σ cash Δ
            within {summary.cash_residual_max.toExponential(1)} · option rows = trade P&L on {summary.trades_checked} trades
            (max {summary.trade_pnl_residual_max.toExponential(1)}) · snapshot {summary.lake_snapshot ?? '—'}
          </div>
        )}
      </div>
      <a
        href={csvUrl}
        download
        className="inline-flex min-h-10 items-center gap-2 rounded-lg border border-line bg-raised px-3 text-sm text-fg hover:bg-line sm:min-h-9"
      >
        <Icon name="download" /> CSV
      </a>
    </Card>
  )
}

function AccountStrip({ date, a }: { date: string; a: Acct | null }) {
  if (!a || a.date !== date) return <Skeleton className="h-[74px]" />
  const stock = a.stock_value ?? 0
  return (
    <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-7">
      <Tile label="Equity" value={money(a.equity)} sub={`cash flow ${smoney(a.cash_flow, 2)}`} />
      <Tile label="Cash" value={money(a.cash)} sub={a.loan > 0 ? `loan ${money(a.loan)}` : a.money_market ? `MM ${money(a.money_market)}` : 'no loan'} tone={a.cash < 0 ? 'neg' : ''} />
      <Tile label="Stock" value={money(stock)} sub={a.gross_leverage ? `gross lev. ${num(a.gross_leverage, 2)}×` : undefined} />
      <Tile label="Options" value={money(a.options_value)} sub={`${a.open} open`} />
      <Tile label="Margin req." value={money(a.bp_used)} sub={`opt ${money(a.options_margin)} · stk ${money(a.stock_initial_requirement)}`} />
      <Tile label="BP available" value={money(a.bp_available)} tone={a.bp_available < 0 ? 'neg' : ''} sub={`entry room ${money(a.entry_room)}`} />
      <Tile
        label="Reconciliation"
        value={Math.abs(a.cash_residual) <= 0.01 ? 'OK' : money(a.cash_residual, 2)}
        tone={Math.abs(a.cash_residual) <= 0.01 ? 'pos' : 'neg'}
        sub={`residual ${a.cash_residual.toExponential(1)}`}
      />
    </div>
  )
}

function fmtVal(v: unknown): string {
  if (v === null || v === undefined) return '—'
  if (typeof v === 'number') return Number.isInteger(v) ? String(v) : Math.abs(v) >= 1000 ? num(v, 2) : String(Number(v.toPrecision(8)))
  if (typeof v === 'string') return v
  return JSON.stringify(v)
}

function KV({ obj }: { obj: Record<string, unknown> }) {
  return (
    <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 text-xs">
      {Object.entries(obj).map(([k, v]) => (
        <div key={k} className="contents">
          <dt className="text-faint">{k.replace(/_/g, ' ')}</dt>
          <dd className="font-mono break-words text-fg tabular-nums">
            {v && typeof v === 'object' && !Array.isArray(v) ? <KV obj={v as Record<string, unknown>} /> : fmtVal(v)}
          </dd>
        </div>
      ))}
    </dl>
  )
}

function Evidence({ r, onPid }: { r: JRow; onPid: (p: number) => void }) {
  return (
    <div className="flex flex-col gap-3 text-sm">
      <div className="text-xs text-muted">
        {longDate(r.date)} · row {r.seq}
        {r.pid !== null && r.pid !== undefined && (
          <>
            {' · '}
            <button type="button" className="text-accent underline-offset-2 hover:underline" onClick={() => onPid(r.pid as number)}>
              position #{r.pid}
            </button>
          </>
        )}
      </div>
      {r.kind === 'decision' && r.detail && <p className="text-sm text-fg">{r.detail}</p>}
      {r.rule && (
        <section>
          <h4 className="mb-1 text-[11px] font-medium tracking-wide text-faint uppercase">Rule</h4>
          <p className="font-mono text-xs break-words text-fg">{r.rule}</p>
        </section>
      )}
      {r.kind !== 'decision' && (
        <dl className="grid grid-cols-3 gap-2 text-xs">
          <div>
            <dt className="text-faint">Reference</dt>
            <dd className="text-fg tabular-nums">{r.ref_price === null ? '—' : num(r.ref_price, 4)}</dd>
          </div>
          <div>
            <dt className="text-faint">Fill / price</dt>
            <dd className="text-fg tabular-nums">{r.price === null ? '—' : num(r.price, 4)}</dd>
          </div>
          <div>
            <dt className="text-faint">Cash Δ</dt>
            <dd className={cx('font-medium tabular-nums', signClass(r.cash_delta))}>{smoney(r.cash_delta, 2)}</dd>
          </div>
        </dl>
      )}
      {r.source && (
        <section>
          <h4 className="mb-1 text-[11px] font-medium tracking-wide text-faint uppercase">Source data</h4>
          <div className="rounded-md border border-line bg-panel-2 px-2.5 py-2">
            <div className="mb-1 font-mono text-xs text-accent">{r.source.table}</div>
            <KV obj={Object.fromEntries(Object.entries(r.source).filter(([k]) => k !== 'table'))} />
          </div>
        </section>
      )}
      {r.evidence && Object.keys(r.evidence).length > 0 && (
        <section>
          <h4 className="mb-1 text-[11px] font-medium tracking-wide text-faint uppercase">
            {r.kind === 'decision' ? 'Decision numbers' : 'Evidence'}
          </h4>
          <KV obj={r.evidence} />
        </section>
      )}
    </div>
  )
}

function MarksCard({ marks, a }: { marks: Mark[]; a: Acct }) {
  return (
    <Card>
      <CardHeader
        title="Open legs at the close"
        sub={`options value ${money(a.options_value, 2)} = Σ side × mark × qty × 100${
          a.options_value_legs !== undefined && Math.abs(a.options_value_legs - a.options_value) > 0.005
            ? ` (legs ${money(a.options_value_legs, 2)}; the spread clamp makes up the difference)`
            : ''
        }`}
      />
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead>
            <tr className="border-y border-line text-left text-[11px] tracking-wide text-faint uppercase">
              <th className="px-3 py-1.5 font-medium">Contract</th>
              <th className="px-2 py-1.5 text-right font-medium">Side × qty</th>
              <th className="px-2 py-1.5 text-right font-medium">Mark</th>
              <th className="px-2 py-1.5 font-medium">Marked by</th>
              <th className="px-3 py-1.5 text-right font-medium">Value</th>
            </tr>
          </thead>
          <tbody>
            {marks.map((m, i) => (
              <tr key={i} className="border-b border-line/60">
                <td className="px-3 py-1.5 font-mono">
                  {m.contract} <span className="text-faint">#{m.pid}</span>
                </td>
                <td className="px-2 py-1.5 text-right tabular-nums">
                  {m.side > 0 ? '+' : ''}
                  {m.side} × {m.qty}
                </td>
                <td className="px-2 py-1.5 text-right tabular-nums">{num(m.mark, 4)}</td>
                <td className={cx('px-2 py-1.5', m.how === 'bar' ? 'text-muted' : 'text-warn')}>
                  {m.how === 'bar' ? 'bar close' : m.how === 'model' ? 'model (no bar)' : `last close ${m.bar_date ?? ''}`}
                </td>
                <td className={cx('px-3 py-1.5 text-right tabular-nums', signClass(m.value))}>{smoney(m.value, 2)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  )
}
