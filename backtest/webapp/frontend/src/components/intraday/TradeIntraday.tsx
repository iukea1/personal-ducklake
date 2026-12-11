import { useEffect, useMemo, useState } from 'react'
import { ApiError } from '../../api'
import { kmoney, num, pct, smoney } from '../../lib/format'
import type { BaseRun, Trade } from '../../types'
import { axisStyle, baseOption, EChart, useIsPhone, usePalette, type ChartOption } from '../EChart'
import { Banner, cx, Icon, Skeleton } from '../ui'
import { openTradeJournal } from '../journal/focus'
import { intradayApi, runKind, type PathMarker, type TradePath } from './api'

/* One trade's minute path (GET /api/runs/{id}/trades/{tid}/intraday): position P&L per minute on a session-aligned
   grid (overnight gaps removed), the bar range band, TP / SL / trailing levels, the underlying, each leg's price,
   and the entry / exit fills linked to their journal rows. */

const PRICE_TEXT: Record<string, string> = { close: 'last 1-minute close', vwap: '1-minute VWAP', mid_hl: '1-minute (high + low) / 2' }

function ranges(flags: string[], want: string): [number, number][] {
  const out: [number, number][] = []
  let s = -1
  flags.forEach((f, i) => {
    if (f === want && s < 0) s = i
    if (f !== want && s >= 0) {
      out.push([s, i - 1])
      s = -1
    }
  })
  if (s >= 0) out.push([s, flags.length - 1])
  return out
}

export function usePath(runId: string, tid: number) {
  const [path, setPath] = useState<TradePath | null>(null)
  const [err, setErr] = useState<string | null>(null)
  useEffect(() => {
    const ac = new AbortController()
    setPath(null)
    setErr(null)
    intradayApi
      .path(runId, tid, ac.signal)
      .then(setPath)
      .catch((e) => {
        if ((e as Error).name !== 'AbortError') setErr(e instanceof ApiError ? e.message : String(e))
      })
    return () => ac.abort()
  }, [runId, tid])
  return { path, err }
}

/** The trade drawer's intraday section (Trades tab, options and portfolio). */
export function TradeIntraday({ run, t }: { run: BaseRun; t: Trade }) {
  const [open, setOpen] = useState(true)
  return (
    <div className="mt-3 border-t border-line pt-3" onClick={(e) => e.stopPropagation()}>
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        className="inline-flex min-h-9 items-center gap-1.5 text-xs font-medium text-fg hover:text-accent sm:min-h-7"
      >
        <Icon name="chev" className={cx('size-3.5 transition-transform', !open && '-rotate-90')} /> Intraday path
        <span className="font-normal text-faint">(1-minute bars, entry → exit)</span>
      </button>
      {open && <TradePathView run={run} tid={t.id} compact />}
    </div>
  )
}

export function TradePathView({ run, tid, compact = false }: { run: BaseRun; tid: number; compact?: boolean }) {
  const { path, err } = usePath(run.id, tid)
  if (err)
    return (
      <div className="mt-2">
        <Banner tone="info">Intraday path unavailable: {err}</Banner>
      </div>
    )
  if (!path)
    return (
      <div className="mt-2 flex flex-col gap-2" aria-busy="true">
        <Skeleton className={compact ? 'h-[200px]' : 'h-[260px]'} />
        <Skeleton className="h-[90px]" />
      </div>
    )
  return <PathBody run={run} p={path} compact={compact} />
}

function PathBody({ run, p, compact }: { run: BaseRun; p: TradePath; compact: boolean }) {
  const pal = usePalette()
  const phone = useIsPhone()
  const kind = runKind(run)
  const group = `ix-${run.id}-${p.trade_id}`
  const pts = p.points
  const n = pts.t.length
  const sessionStarts = useMemo(() => {
    const s = new Set<number>()
    pts.session.forEach((d, i) => {
      if (i === 0 || pts.session[i - 1] !== d) s.add(i)
    })
    return s
  }, [pts])
  const nSess = sessionStarts.size
  const low = useMemo(() => {
    let i = 0
    pts.lo.forEach((v, j) => {
      if (v < pts.lo[i]) i = j
    })
    return i
  }, [pts])
  const high = useMemo(() => {
    let i = 0
    pts.hi.forEach((v, j) => {
      if (v > pts.hi[i]) i = j
    })
    return i
  }, [pts])

  const xAxis = useMemo(
    () => ({
      type: 'category' as const,
      data: pts.t,
      boundaryGap: false,
      ...axisStyle(pal, phone),
      axisLabel: {
        color: pal.faint,
        hideOverlap: true,
        interval: (i: number) => (nSess <= 2 ? pts.m[i] % 60 === 0 || sessionStarts.has(i) : sessionStarts.has(i)),
        formatter: (v: string, i: number) => (nSess <= 2 && !sessionStarts.has(i) ? v.slice(6) : v.slice(0, 5)),
      },
      splitLine: { show: true, interval: (i: number) => sessionStarts.has(i), lineStyle: { color: pal.grid } },
    }),
    [pts, pal, phone, nSess, sessionStarts],
  )
  const zoom = n > 400 ? [{ type: 'inside' as const }, { type: 'slider' as const, height: 16, bottom: 4, borderColor: pal.border, textStyle: { color: pal.faint } }] : [{ type: 'inside' as const }]

  const main = useMemo<ChartOption>(() => {
    const b = baseOption(pal, phone)
    const lv = p.levels
    const marks: { yAxis: number; name: string; lineStyle: { color: string; type: 'dashed' | 'solid' } }[] = []
    if (lv.tp !== null) marks.push({ yAxis: lv.tp, name: `TP ${pct(lv.tp_pct, 0)}`, lineStyle: { color: pal.pos, type: 'dashed' } })
    if (lv.sl !== null) marks.push({ yAxis: lv.sl, name: `SL ${pct(lv.sl_pct, 0)}`, lineStyle: { color: pal.neg, type: 'dashed' } })
    const uncovered = ranges(pts.flag, 'daily').map(([a, z]) => [
      { xAxis: pts.t[a], itemStyle: { color: pal.grid } },
      { xAxis: pts.t[z] },
    ])
    const fillPts = p.markers.map((m) => ({
      value: [m.idx, m.pnl ?? pts.pnl[m.idx]],
      symbol: m.kind === 'entry' ? 'triangle' : 'diamond',
      symbolSize: 11,
      itemStyle: { color: m.kind === 'entry' ? pal.accent : (m.pnl ?? 0) >= 0 ? pal.pos : pal.neg, borderColor: pal.panel, borderWidth: 1.5 },
      marker: m,
    }))
    const hasUnder = pts.under.some((v) => v !== null)
    return {
      ...b,
      grid: { ...b.grid, top: 28, right: hasUnder ? (phone ? 8 : 12) : b.grid.right, bottom: n > 400 ? 28 : 8 },
      legend: { ...b.legend, data: ['P&L', 'Bar range', ...(p.levels.trailing_pct ? ['Trailing stop'] : []), ...(hasUnder ? [`${p.underlying.symbol}`] : [])] },
      tooltip: {
        ...b.tooltip,
        trigger: 'axis',
        formatter: (ps: { dataIndex: number; seriesName: string }[]) => {
          const i = ps[0]?.dataIndex ?? 0
          const legs = p.legs.map((l, k) => `${l.label} ${num(pts.legs[k]?.[i])}`).join(' · ')
          const fill = p.markers.filter((m) => m.idx === i).map((m) => `<br/><b>${m.kind === 'entry' ? 'Entry' : `Exit (${m.reason})`}</b> ${m.et === 'close' ? 'at the close' : `${m.et} ET`}: ${num(m.per_share)}/sh`)
          return `<b>${pts.session[i]} ${pts.t[i].slice(6)} ET</b>${pts.flag[i] === 'daily' ? ' <span style="color:' + pal.warn + '">no minute bars: daily close</span>' : ''}<br/>P&L <b style="color:${pts.pnl[i] >= 0 ? pal.pos : pal.neg}">${smoney(pts.pnl[i])}</b> <span style="color:${pal.faint}">bar range ${smoney(pts.lo[i])} … ${smoney(pts.hi[i])}</span><br/>${legs}${pts.trail[i] !== null && pts.trail[i] !== undefined ? `<br/>trailing stop at ${smoney(pts.trail[i])}` : ''}${pts.under[i] !== null ? `<br/>${p.underlying.symbol} ${num(pts.under[i])}` : ''}${fill.join('')}`
        },
      },
      xAxis,
      yAxis: [
        { type: 'value', scale: true, ...axisStyle(pal, phone), axisLabel: { color: pal.faint, formatter: (v: number) => (Math.abs(v) >= 1e4 ? kmoney(v) : smoney(v)) } },
        ...(hasUnder ? [{ type: 'value' as const, scale: true, position: 'right' as const, ...axisStyle(pal, phone), splitLine: { show: false }, axisLabel: { color: pal.faint, formatter: (v: number) => num(v, 0) } }] : []),
      ],
      dataZoom: zoom,
      series: [
        { name: 'Bar range', type: 'line', data: pts.lo, stack: 'band', stackStrategy: 'all', symbol: 'none', lineStyle: { opacity: 0 }, silent: true, tooltip: { show: false }, itemStyle: { color: pal.accentSoft } },
        {
          name: 'Bar range',
          type: 'line',
          data: pts.hi.map((h, i) => h - pts.lo[i]),
          stack: 'band',
          stackStrategy: 'all',
          symbol: 'none',
          lineStyle: { opacity: 0 },
          areaStyle: { color: pal.accentSoft, opacity: 1 },
          itemStyle: { color: pal.accentSoft },
          silent: true,
          markArea: uncovered.length ? { silent: true, data: uncovered } : undefined,
        },
        {
          name: 'P&L',
          type: 'line',
          data: pts.pnl,
          symbol: 'none',
          lineStyle: { width: 1.6, color: pal.accent },
          itemStyle: { color: pal.accent },
          markLine: marks.length
            ? { symbol: 'none', silent: true, label: { color: pal.muted, fontSize: 10, formatter: (x: { name: string }) => x.name, position: 'insideStartTop' }, data: marks }
            : undefined,
          markPoint: {
            symbol: 'circle',
            symbolSize: 6,
            label: { show: !phone, color: pal.muted, fontSize: 10, position: 'bottom', formatter: (x: { name: string }) => x.name },
            data: [
              { name: `low ${smoney(pts.lo[low])}`, coord: [low, pts.lo[low]], itemStyle: { color: pal.neg } },
              { name: `high ${smoney(pts.hi[high])}`, coord: [high, pts.hi[high]], itemStyle: { color: pal.pos }, label: { position: 'top' } },
            ],
          },
        },
        ...(p.levels.trailing_pct
          ? [{ name: 'Trailing stop', type: 'line' as const, data: pts.trail, symbol: 'none', step: 'end' as const, lineStyle: { width: 1, type: 'dashed' as const, color: pal.warn }, itemStyle: { color: pal.warn } }]
          : []),
        ...(hasUnder
          ? [{ name: `${p.underlying.symbol}`, type: 'line' as const, yAxisIndex: 1, data: pts.under, symbol: 'none', connectNulls: true, step: 'end' as const, lineStyle: { width: 1, color: pal.bench, opacity: 0.8 }, itemStyle: { color: pal.bench }, z: 1 }]
          : []),
        { name: 'Fills', type: 'scatter', data: fillPts, z: 10, tooltip: { show: false }, cursor: 'pointer' },
      ],
    }
  }, [p, pts, pal, phone, xAxis, zoom, n, low, high])

  const legsOpt = useMemo<ChartOption>(() => {
    const b = baseOption(pal, phone)
    return {
      ...b,
      grid: { ...b.grid, top: 22, bottom: n > 400 ? 8 : 8 },
      legend: { ...b.legend, data: p.legs.map((l) => l.label) },
      tooltip: { ...b.tooltip, trigger: 'axis', valueFormatter: (v: number) => num(v) },
      xAxis: { ...xAxis, axisLabel: { ...xAxis.axisLabel, show: false } },
      yAxis: { type: 'value', scale: true, ...axisStyle(pal, phone), splitNumber: 2, axisLabel: { color: pal.faint, formatter: (v: number) => num(v) } },
      dataZoom: [{ type: 'inside' }],
      series: p.legs.map((l, k) => ({
        name: l.label,
        type: 'line',
        data: pts.legs[k],
        symbol: 'none',
        step: 'end',
        lineStyle: { width: 1.2, color: pal.series[k % pal.series.length] },
        itemStyle: { color: pal.series[k % pal.series.length] },
      })),
    }
  }, [p, pts, pal, phone, xAxis, n])

  const c = p.coverage
  const g = c.gold
  return (
    <div className="mt-2 flex flex-col gap-1">
      <div className="flex flex-wrap items-baseline gap-x-4 gap-y-0.5 text-xs text-muted">
        <span>
          <b className="text-fg">#{p.trade_id}</b> {p.legs.map((l) => l.label).join(' / ')} × {p.qty}
        </span>
        <span>
          entry {p.entry_date.slice(5)} {p.markers[0]?.et === 'close' ? 'at the close' : `${p.markers[0]?.et} ET`} · {num(p.credit)}/sh
        </span>
        <span>
          exit {p.exit_date?.slice(5)} {p.markers.at(-1)?.et === 'close' ? 'at the close' : `${p.markers.at(-1)?.et} ET`} · {p.exit_reason}
        </span>
        <span>
          path low <b className="text-neg">{smoney(pts.lo[low])}</b> ({pts.t[low]}) · high <b className="text-pos">{smoney(pts.hi[high])}</b> ({pts.t[high]})
        </span>
      </div>
      <EChart option={main} height={compact ? (phone ? 200 : 230) : phone ? 240 : 290} group={group} onClick={(e) => {
        const m = (e as unknown as { data?: { marker?: PathMarker } }).data?.marker
        if (m) openTradeJournal(kind, { runId: run.id, pid: p.trade_id, date: m.date })
      }} />
      <EChart option={legsOpt} height={compact ? 100 : 120} group={group} />
      <p className={cx('text-xs', c.daily_sessions ? 'text-warn' : 'text-faint')}>
        <b>Minute coverage:</b> {c.minute_sessions} of {c.sessions} held session{c.sessions === 1 ? '' : 's'} ({pct(c.pct, 0)}) · {c.bars.toLocaleString()} option bars
        {c.daily_sessions > 0 && ` · ${c.daily_sessions} session${c.daily_sessions === 1 ? '' : 's'} without minute bars drawn at the daily close (shaded)`}
      </p>
      <p className="text-xs text-faint">
        {p.resolution_min}-minute grid (bucket last, band = bar range) · legs at the {PRICE_TEXT[p.minute_price] ?? p.minute_price}, each carried from its previous close mark until it trades · P&L gross of fees ·{' '}
        {p.underlying.source ? `${p.underlying.symbol} from ${p.underlying.source}` : p.underlying.note}
        {!g.option_intraday_daily || !g.stock_bars_1h ? '' : ' · gold tables live'}
      </p>
      <FillList run={run} p={p} />
    </div>
  )
}

function FillList({ run, p }: { run: BaseRun; p: TradePath }) {
  const kind = runKind(run)
  if (!p.journal)
    return <p className="text-xs text-faint">No audit journal for this run: fills drawn at the daily close from the trade row.</p>
  return (
    <ul className="mt-1 flex flex-col gap-1 text-xs">
      {p.markers.map((m, i) => (
        <li key={i} className="flex flex-wrap items-baseline gap-x-2">
          <span className={cx('rounded px-1.5 py-px text-[11px] font-medium', m.kind === 'entry' ? 'bg-accent-soft text-accent' : (m.pnl ?? 0) >= 0 ? 'bg-pos/15 text-pos' : 'bg-neg-soft text-neg')}>
            {m.kind === 'entry' ? 'Entry' : `Exit · ${m.reason}`}
          </span>
          <span className="text-muted tabular-nums">
            {m.date} {m.et === 'close' ? 'close' : `${m.et} ET`}
          </span>
          <span className="min-w-0 text-fg">
            {m.rows
              .filter((r) => r.kind !== 'option_adj')
              .map((r) => `${r.action ?? ''} ${r.qty ?? ''} ${r.contract ?? ''} @ ${num(r.price, 4)}${r.minute !== null ? ` (1-min ${r.field ?? ''} ${r.et} ET)` : r.source_table ? ` (${r.source_table.replace('lake.', '')})` : ''}`)
              .join(' · ')}
          </span>
          <button
            type="button"
            onClick={() => openTradeJournal(kind, { runId: run.id, pid: p.trade_id, date: m.date })}
            className="inline-flex items-center gap-1 text-accent hover:underline"
          >
            <Icon name="open" className="size-3" /> journal row{m.rows.length > 1 ? 's' : ''}
          </button>
        </li>
      ))}
    </ul>
  )
}
