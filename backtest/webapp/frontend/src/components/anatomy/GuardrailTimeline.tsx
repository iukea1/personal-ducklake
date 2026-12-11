import { useEffect, useMemo, useState } from 'react'
import { ApiError, req } from '../../api'
import { longDate, num } from '../../lib/format'
import { EChart, useIsPhone, usePalette, type ChartOption } from '../EChart'
import { Banner, Button, Card, CardHeader, cx, Icon, Skeleton } from '../ui'
import { openTradeJournal } from '../journal/focus'
import { journalUrl, type JRow } from '../journal/JournalTab'
import type { GuardItem, GuardLane } from './types'
import { esc, timeAxis } from './kit'

const LANE_H = 30

/** One swimlane per guard rail (caps, stops, margin, entry skips by reason), a mark per session it fired; click a
 *  mark for the decisions' evidence. */
export function GuardrailTimeline({
  runId,
  kind,
  lanes,
  items,
  start,
  end,
}: {
  runId: string
  kind: 'options' | 'portfolio'
  lanes: GuardLane[]
  items: GuardItem[]
  start: string | null
  end: string | null
}) {
  const pal = usePalette()
  const phone = useIsPhone()
  const [sel, setSel] = useState<GuardItem | null>(null)
  const option = useMemo<ChartOption>(() => {
    const ids = lanes.map((l) => l.id)
    const tone = (id: string) =>
      id.startsWith('skip:')
        ? pal.muted
        : id === 'margin_call' || id === 'drawdown' || id === 'trailing'
          ? pal.neg
          : id === 'margin_warning'
            ? pal.warn
            : pal.accent
    // caps and skips fire often (daily entries): a thin tick per session, its height = contracts cut (caps) or the
    // number of decisions (skips); the rare stops and margin events get a full marker
    const tick = (id: string) => id.startsWith('skip:') || id.endsWith('_cap')
    const shape = (id: string) => (tick(id) ? 'rect' : id === 'drawdown' ? 'pin' : 'diamond')
    const label = (l: GuardLane) =>
      `${l.label} · ${l.count.toLocaleString()}${l.contracts_cut !== null && l.contracts_cut !== undefined ? ` · −${l.contracts_cut.toLocaleString()} ct` : ''}`
    const size = (x: GuardItem, id: string): number | number[] =>
      tick(id)
        ? [3, Math.min(6 + Math.sqrt(x.cut ?? x.n) * 3, LANE_H - 6)]
        : id === 'drawdown' ? 16 : 12
    const series = lanes.map((l) => ({
      name: l.label,
      type: 'scatter',
      symbol: shape(l.id),
      cursor: 'pointer',
      itemStyle: { color: tone(l.id), opacity: l.id.startsWith('skip:') ? 0.6 : 0.9, ...(tick(l.id) ? {} : { borderColor: pal.panel, borderWidth: 1 }) },
      data: items
        .filter((x) => x.lane === l.id)
        .map((x) => {
          const isSel = !!sel && sel.lane === x.lane && sel.date === x.date
          const resume = x.reasons.length === 1 && x.reasons[0] === 'drawdown resume'
          return {
            value: [x.date, ids.indexOf(l.id)],
            item: x,
            symbolSize: size(x, l.id),
            ...(resume ? { symbol: 'emptyCircle' } : {}),
            itemStyle: {
              color: resume ? pal.pos : tone(l.id),
              ...(isSel ? { color: pal.text, borderColor: pal.text, borderWidth: 2, opacity: 1 } : {}),
            },
          }
        }),
    }))
    return {
      animation: false,
      textStyle: { fontFamily: getComputedStyle(document.body).fontFamily, color: pal.muted, fontSize: phone ? 10 : 11 },
      grid: { left: 8, right: phone ? 8 : 16, top: 8, bottom: 8, containLabel: true },
      tooltip: {
        trigger: 'item',
        backgroundColor: pal.panel,
        borderColor: pal.border,
        textStyle: { color: pal.text, fontSize: 12 },
        extraCssText: 'box-shadow: 0 6px 20px rgba(0,0,0,.25); border-radius: 8px;',
        confine: true,
        formatter: (p: { data: { item: GuardItem } }) => {
          const x = p.data.item
          const syms = x.symbols.length ? ` · ${esc(x.symbols.slice(0, 6).join(', '))}${x.symbols.length > 6 ? ` +${x.symbols.length - 6}` : ''}` : ''
          return `<b>${esc(x.reasons.join(' / '))}</b>${x.n > 1 ? ` ×${x.n}` : ''}${syms} · ${longDate(x.date)}${x.cut ? `<br/>contracts cut <b>${x.cut}</b>` : ''}<div style="max-width:360px;white-space:normal;color:${pal.muted}">${esc(x.detail)}${x.n > 1 ? ' …' : ''}</div><span style="color:${pal.accent}">click for the evidence</span>`
        },
      },
      xAxis: { ...timeAxis(pal, start, end), position: 'top' },
      yAxis: {
        type: 'category',
        data: lanes.map(label),
        inverse: true,
        axisLine: { show: false },
        axisTick: { show: false },
        splitArea: { show: true, areaStyle: { color: ['transparent', pal.grid] } },
        axisLabel: { color: pal.muted, fontSize: phone ? 10 : 11, interval: 0 },
      },
      dataZoom: [{ type: 'inside', xAxisIndex: 0, filterMode: 'none' }],
      series,
    }
  }, [lanes, items, pal, phone, start, end, sel])
  if (!lanes.length)
    return (
      <Card>
        <CardHeader title="Guard rails" sub="No guard rail fired and no entry was skipped in this run." />
      </Card>
    )
  return (
    <Card>
      <CardHeader
        title="Guard rails"
        sub="Every cap, stop, margin event and skipped entry: one lane per rule (decisions, and for the caps the contracts cut). A tick per session it fired, taller for more contracts cut (caps) or more decisions (skips). Click a mark for the decisions' numbers; scroll to zoom."
      />
      <div className="px-2 pb-2">
        <EChart
          option={option}
          height={Math.max(lanes.length * LANE_H + 40, 120)}
          onClick={(p) => {
            const it = (p as unknown as { data?: { item?: GuardItem } }).data?.item
            if (it) setSel(sel && sel.lane === it.lane && sel.date === it.date ? null : it)
          }}
        />
      </div>
      {sel && <DecisionEvidence runId={runId} kind={kind} item={sel} label={lanes.find((l) => l.id === sel.lane)?.label ?? sel.lane} onClose={() => setSel(null)} />}
    </Card>
  )
}

function DecisionEvidence({
  runId,
  kind,
  item,
  label,
  onClose,
}: {
  runId: string
  kind: 'options' | 'portfolio'
  item: GuardItem
  label: string
  onClose: () => void
}) {
  const [rows, setRows] = useState<JRow[] | null>(null)
  const [pick, setPick] = useState(0)
  const [err, setErr] = useState<string | null>(null)
  const kinds = item.reasons.map((r) => `decision:${r}`).join(',')
  useEffect(() => {
    let live = true
    setRows(null)
    setErr(null)
    setPick(0)
    req<{ rows: JRow[] }>('GET', journalUrl(runId, { date: item.date, kind: kinds, limit: 5000 }))
      .then((r) => {
        if (!live) return
        const want = new Set(item.seqs)
        const hit = r.rows.filter((x) => want.has(x.seq))
        if (!hit.length) setErr('decision rows not found in the journal')
        setRows(hit)
      })
      .catch((e: ApiError) => live && setErr(e.message))
    return () => {
      live = false
    }
  }, [runId, item, kinds])
  const row = rows?.[pick] ?? null
  return (
    <div className="fade-in border-t border-line px-4 py-3">
      <div className="mb-2 flex items-start justify-between gap-2">
        <div className="min-w-0 text-sm font-semibold text-fg">
          {label} · {longDate(item.date)}
          <span className="ml-2 text-xs font-normal text-muted">
            {item.n} decision{item.n === 1 ? '' : 's'}
            {item.cut ? ` · ${item.cut} contracts cut` : ''}
          </span>
        </div>
        <div className="flex shrink-0 items-center gap-1">
          <Button
            variant="subtle"
            className="text-xs"
            onClick={() => openTradeJournal(kind, { runId, pid: null, date: item.date, kind: kinds, label })}
          >
            <Icon name="open" className="size-3.5" /> Journal
          </Button>
          <Button variant="ghost" aria-label="Close evidence" onClick={onClose} className="px-2">
            <Icon name="close" />
          </Button>
        </div>
      </div>
      {err ? (
        <Banner tone="error">{err}</Banner>
      ) : !rows ? (
        <Skeleton className="h-24" />
      ) : (
        <div className={cx('grid gap-3', rows.length > 1 && 'md:grid-cols-[minmax(0,300px)_minmax(0,1fr)]')}>
          {rows.length > 1 && (
            <ul className="max-h-72 overflow-auto rounded-md border border-line" aria-label="Decisions this session">
              {rows.map((r, i) => (
                <li key={r.seq}>
                  <button
                    type="button"
                    onClick={() => setPick(i)}
                    className={cx('w-full border-b border-line/60 px-2.5 py-1.5 text-left text-xs', i === pick ? 'bg-accent-soft text-fg' : 'text-muted hover:bg-panel-2 hover:text-fg')}
                  >
                    <span className="text-faint tabular-nums">#{r.seq}</span> {r.symbol ? <b className="text-fg">{r.symbol}</b> : null}{' '}
                    <span className="line-clamp-1">{r.detail}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
          {row && (
            <div className="min-w-0">
              <p className="mb-2 text-xs text-fg">
                <span className="text-faint">{row.reason} · row {row.seq}: </span>
                {row.detail}
              </p>
              {row.evidence && Object.keys(row.evidence).length ? (
                <KV obj={row.evidence} />
              ) : (
                <p className="text-xs text-faint">This decision carries no numbers (evidence) beyond its text.</p>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  )
}

function fmt(v: unknown): string {
  if (v === null || v === undefined) return '—'
  if (typeof v === 'number') return Number.isInteger(v) ? v.toLocaleString() : Math.abs(v) >= 1000 ? num(v, 2) : String(Number(v.toPrecision(6)))
  if (typeof v === 'string') return v
  if (Array.isArray(v)) return v.map(fmt).join(', ')
  return JSON.stringify(v)
}

function KV({ obj, depth = 0 }: { obj: Record<string, unknown>; depth?: number }) {
  return (
    <dl className={cx('grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 text-xs', depth === 0 && 'lg:grid-cols-[auto_minmax(0,1fr)_auto_minmax(0,1fr)]')}>
      {Object.entries(obj).map(([k, v]) => (
        <div key={k} className="contents">
          <dt className="text-faint">{k.replace(/_/g, ' ')}</dt>
          <dd className="font-mono break-words text-fg tabular-nums">
            {v && typeof v === 'object' && !Array.isArray(v) ? <KV obj={v as Record<string, unknown>} depth={depth + 1} /> : fmt(v)}
          </dd>
        </div>
      ))}
    </dl>
  )
}
