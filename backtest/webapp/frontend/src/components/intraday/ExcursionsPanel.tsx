import { useEffect, useMemo, useState } from 'react'
import { ApiError } from '../../api'
import { int, money, pct, smoney } from '../../lib/format'
import type { BaseRun } from '../../types'
import { axisStyle, baseOption, EChart, useIsPhone, usePalette, type ChartOption } from '../EChart'
import { Banner, Button, Card, CardHeader, Chip, cx, Icon, Segmented, Skeleton, Spinner } from '../ui'
import { intradayApi, type Excursion, type Excursions } from './api'

/* MAE / MFE of every trade (GET /api/runs/{id}/excursions): MAE vs final P&L scatter coloured by exit reason with the
   run's TP / SL lines, MAE and MFE histograms, and the "how often" summary. Definitions: optlab/intraday_paths.py. */

type Unit = 'pct' | 'usd'
type Axis = 'mae' | 'mfe'

const METHOD_TEXT: Record<string, string> = {
  minute: 'minute bars',
  daily: 'daily high/low (no minute bars)',
  'minute+daily': 'minute + daily bars',
  bound: 'bound from per-leg daily extremes',
  'minute+bound': 'minute bars + per-leg bound',
  none: 'no bars',
}

const median = (xs: number[]) => {
  if (!xs.length) return null
  const s = [...xs].sort((a, b) => a - b)
  const m = s.length >> 1
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2
}

export function useExcursions(runId: string) {
  const [data, setData] = useState<Excursions | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const load = (refresh = false, signal?: AbortSignal) => {
    setBusy(true)
    setErr(null)
    intradayApi
      .excursions(runId, refresh, signal)
      .then(setData)
      .catch((e) => {
        if ((e as Error).name !== 'AbortError') setErr(e instanceof ApiError ? e.message : String(e))
      })
      .finally(() => setBusy(false))
  }
  useEffect(() => {
    const ac = new AbortController()
    setData(null)
    load(false, ac.signal)
    return () => ac.abort()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runId])
  return { data, err, busy, reload: () => load(true) }
}

export function ExcursionsPanel({ run, selected, onSelect }: { run: BaseRun; selected: number | null; onSelect: (id: number) => void }) {
  const { data, err, busy, reload } = useExcursions(run.id)
  const [unit, setUnit] = useState<Unit>('pct')
  const [axis, setAxis] = useState<Axis>('mae')
  if (err) return <Banner tone="error">MAE / MFE failed: {err}</Banner>
  if (!data)
    return (
      <Card className="p-4" aria-busy="true">
        <div className="mb-3 flex items-center gap-2 text-sm text-muted">
          <Spinner className="size-4" /> Reading each trade's minute bars…
        </div>
        <Skeleton className="h-[300px]" />
      </Card>
    )
  if (!data.trades.length) return <Card className="p-6 text-center text-sm text-muted">No closed trades: nothing to measure.</Card>
  const c = data.coverage
  return (
    <Card>
      <CardHeader
        title="Maximum adverse / favourable excursion"
        sub={`How far each trade went against you (MAE) and for you (MFE) between its entry and exit fills, gross of fees, against its final P&L`}
        right={
          <div className="flex flex-wrap items-center gap-2">
            <div className="w-40">
              <Segmented label="X axis" size="sm" value={axis} onChange={setAxis} options={[{ value: 'mae', label: 'MAE' }, { value: 'mfe', label: 'MFE' }]} />
            </div>
            <div className="w-52">
              <Segmented label="Units" size="sm" value={unit} onChange={setUnit} options={[{ value: 'pct', label: '% premium' }, { value: 'usd', label: '$' }]} />
            </div>
            <Button variant="ghost" onClick={reload} disabled={busy} title="Recompute from the lake (the result is kept 15 min per run)">
              {busy ? <Spinner className="size-3.5" /> : <Icon name="refresh" className="size-3.5" />}
            </Button>
          </div>
        }
      />
      <div className={cx('mx-4 mb-2 rounded-lg border px-3 py-2 text-xs', (c.pct ?? 0) < 1 ? 'border-warn/40 bg-warn/10 text-fg' : 'border-line bg-panel-2 text-muted')}>
        <b>Coverage:</b> {int(c.minute_sessions)} of {int(c.sessions)} held sessions ({pct(c.pct, 0)}) have 1-minute bars;{' '}
        {c.trades_full_minute ?? 0} of {data.trades.length} trades fully minute-covered, {c.trades_no_minute ?? 0} none.
        {(c.pct ?? 0) < 1 && ' Sessions without minute bars use the daily high/low (exact for one leg, a bound for several).'}
        {c.multi_leg_mode === 'bound' && ' Multi-leg trades exceed the minute read cap: all use the per-leg bound.'}
        {c.journal === false && ' No audit journal: fills assumed at the close.'}
        <span className="text-faint"> · {data.sources.daily_extremes ?? data.sources.multi_leg_minutes ?? data.sources.daily_bars} · {data.cached ? 'cached' : `${data.seconds.toFixed(2)} s`}</span>
      </div>
      <Scatter data={data} unit={unit} axis={axis} selected={selected} onSelect={onSelect} />
      <Summary data={data} />
      <div className="grid grid-cols-1 gap-2 px-2 pb-3 sm:grid-cols-2">
        <Histogram data={data} which="mae" />
        <Histogram data={data} which="mfe" />
      </div>
    </Card>
  )
}

function val(e: Excursion, k: 'mae' | 'mfe' | 'pnl', unit: Unit): number | null {
  if (unit === 'usd') return k === 'pnl' ? e.pnl : e[k]
  return k === 'pnl' ? e.pnl_pct : k === 'mae' ? e.mae_pct : e.mfe_pct
}

function Scatter({ data, unit, axis, selected, onSelect }: { data: Excursions; unit: Unit; axis: Axis; selected: number | null; onSelect: (id: number) => void }) {
  const pal = usePalette()
  const phone = useIsPhone()
  const reasons = useMemo(() => {
    const m = new Map<string, number>()
    data.trades.forEach((t) => m.set(t.exit_reason, (m.get(t.exit_reason) ?? 0) + 1))
    return [...m.entries()].sort((a, b) => b[1] - a[1]).map(([r]) => r)
  }, [data])
  const option = useMemo<ChartOption>(() => {
    const b = baseOption(pal, phone)
    const fmt = (v: number) => (unit === 'pct' ? pct(v, 0) : Math.abs(v) >= 1e4 ? `${v < 0 ? '-' : ''}$${(Math.abs(v) / 1e3).toFixed(0)}k` : smoney(v))
    const lines: object[] = []
    if (unit === 'pct') {
      if (axis === 'mae' && data.sl_pct) lines.push({ xAxis: -data.sl_pct, name: `SL −${pct(data.sl_pct, 0)}`, lineStyle: { color: pal.neg, type: 'dashed' } })
      if (axis === 'mfe' && data.tp_pct) lines.push({ xAxis: data.tp_pct, name: `TP ${pct(data.tp_pct, 0)}`, lineStyle: { color: pal.pos, type: 'dashed' } })
      if (data.tp_pct) lines.push({ yAxis: data.tp_pct, name: `TP ${pct(data.tp_pct, 0)}`, lineStyle: { color: pal.pos, type: 'dashed' } })
      if (data.sl_pct) lines.push({ yAxis: -data.sl_pct, name: `SL −${pct(data.sl_pct, 0)}`, lineStyle: { color: pal.neg, type: 'dashed' } })
    }
    lines.push({ yAxis: 0, name: '', lineStyle: { color: pal.border, type: 'solid' } })
    return {
      ...b,
      grid: { ...b.grid, top: 34, left: 12, right: 16, bottom: 24 },
      legend: { ...b.legend, data: reasons },
      tooltip: {
        ...b.tooltip,
        trigger: 'item',
        formatter: (p: { data: { e: Excursion } }) => {
          const e = p.data.e
          return `<b>#${e.id}</b> ${e.symbol ?? ''} ${e.legs} × ${e.qty}<br/>${e.entry_date} ${e.entry_et} → ${e.exit_date ?? ''} ${e.exit_et} · ${e.exit_reason}<br/>MAE <b style="color:${pal.neg}">${smoney(e.mae)}</b> (${pct(e.mae_pct, 0)}) at ${e.mae_at}<br/>MFE <b style="color:${pal.pos}">${smoney(e.mfe)}</b> (${pct(e.mfe_pct, 0)}) at ${e.mfe_at}<br/>final P&L <b>${smoney(e.pnl)}</b> (${pct(e.pnl_pct, 0)} of ${money(e.premium_usd)} premium)<br/><span style="color:${pal.faint}">${METHOD_TEXT[e.method] ?? e.method} · ${e.minute_sessions}/${e.sessions} sessions with minute bars · click: intraday path</span>`
        },
      },
      xAxis: {
        type: 'value',
        name: axis === 'mae' ? 'MAE (worst unrealized P&L)' : 'MFE (best unrealized P&L)',
        nameLocation: 'middle',
        nameGap: 22,
        nameTextStyle: { color: pal.faint, fontSize: 11 },
        scale: true,
        ...axisStyle(pal, phone),
        axisLabel: { color: pal.faint, formatter: fmt },
      },
      yAxis: { type: 'value', scale: true, ...axisStyle(pal, phone), axisLabel: { color: pal.faint, formatter: fmt } },
      series: reasons.map((r, k) => ({
        name: r,
        type: 'scatter',
        cursor: 'pointer',
        symbolSize: (_v: unknown, p: { data: { e: Excursion } }) => (p.data.e.id === selected ? 15 : phone ? 8 : 10),
        itemStyle: { color: r === 'stop loss' ? pal.neg : r === 'take profit' ? pal.pos : pal.series[k % pal.series.length], opacity: 0.85, borderColor: pal.panel, borderWidth: 1 },
        data: data.trades
          .filter((e) => e.exit_reason === r)
          .map((e) => ({
            value: [val(e, axis, unit), val(e, 'pnl', unit)],
            e,
            ...(e.id === selected ? { itemStyle: { borderColor: pal.text, borderWidth: 2 } } : {}),
          })),
        ...(k === 0 ? { markLine: { symbol: 'none', silent: true, label: { color: pal.muted, fontSize: 10, position: 'insideStartTop', formatter: (x: { name: string }) => x.name }, data: lines } } : {}),
      })),
    }
  }, [data, unit, axis, pal, phone, reasons, selected])
  return (
    <div className="px-2">
      <div className="px-2 text-xs text-faint">y: final P&L (net of fees) · x: {axis === 'mae' ? 'MAE' : 'MFE'}, gross · click a point for its minute path</div>
      <EChart option={option} height={phone ? 280 : 340} onClick={(p) => onSelect((p as unknown as { data: { e: Excursion } }).data.e.id)} />
      {unit === 'usd' && <p className="px-2 text-xs text-faint">TP / SL lines are drawn in % of premium (each trade's premium differs in $).</p>}
    </div>
  )
}

const UP = [0.25, 0.5, 0.75, 1]
const DOWN = [0.5, 1, 2, 3]

function Summary({ data }: { data: Excursions }) {
  const [up, setUp] = useState(data.tp_pct ?? 0.5)
  const [down, setDown] = useState(data.sl_pct ?? 1)
  const ups = [...new Set([...UP, ...(data.tp_pct ? [data.tp_pct] : [])])].sort((a, b) => a - b)
  const downs = [...new Set([...DOWN, ...(data.sl_pct ? [data.sl_pct] : [])])].sort((a, b) => a - b)
  const tr = data.trades
  const losers = tr.filter((e) => e.pnl <= 0)
  const winners = tr.filter((e) => e.pnl > 0)
  const upL = losers.filter((e) => (e.mfe_pct ?? 0) >= up - 1e-9).length
  const downW = winners.filter((e) => (e.mae_pct ?? 0) <= -down + 1e-9).length
  const touchedTp = data.tp_pct ? tr.filter((e) => (e.mfe_pct ?? 0) >= data.tp_pct! - 1e-9 && e.exit_reason !== 'take profit').length : null
  const touchedSl = data.sl_pct ? tr.filter((e) => (e.mae_pct ?? 0) <= -data.sl_pct! + 1e-9 && e.exit_reason !== 'stop loss').length : null
  const mw = median(winners.map((e) => e.mae_pct ?? 0))
  const ml = median(losers.map((e) => e.mae_pct ?? 0))
  const fw = median(winners.map((e) => e.mfe_pct ?? 0))
  const fl = median(losers.map((e) => e.mfe_pct ?? 0))
  const givenBack = median(losers.map((e) => (e.mfe ?? 0) - e.pnl))
  return (
    <div className="flex flex-col gap-2 px-4 pt-1 pb-3 text-sm">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <span>
          <b className="text-fg tabular-nums">{losers.length ? pct(upL / losers.length, 0) : '—'}</b>{' '}
          <span className="text-muted">
            of losers ({upL} of {losers.length}) were ever up ≥
          </span>
        </span>
        {ups.map((u) => (
          <Chip key={u} active={Math.abs(up - u) < 1e-9} onClick={() => setUp(u)}>
            {pct(u, 0)}
            {u === data.tp_pct ? ' (TP)' : ''}
          </Chip>
        ))}
        <span className="text-muted">of premium</span>
      </div>
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <span>
          <b className="text-fg tabular-nums">{winners.length ? pct(downW / winners.length, 0) : '—'}</b>{' '}
          <span className="text-muted">
            of winners ({downW} of {winners.length}) were ever down ≥
          </span>
        </span>
        {downs.map((u) => (
          <Chip key={u} active={Math.abs(down - u) < 1e-9} onClick={() => setDown(u)}>
            {pct(u, 0)}
            {u === data.sl_pct ? ' (SL)' : ''}
          </Chip>
        ))}
        <span className="text-muted">of premium</span>
      </div>
      <div className="flex flex-wrap gap-x-5 gap-y-1 text-xs text-muted">
        <span>
          median MAE winners <b className="text-fg">{pct(mw, 0)}</b> · losers <b className="text-fg">{pct(ml, 0)}</b>
        </span>
        <span>
          median MFE winners <b className="text-fg">{pct(fw, 0)}</b> · losers <b className="text-fg">{pct(fl, 0)}</b>
        </span>
        {losers.length > 0 && (
          <span>
            losers gave back a median <b className="text-fg">{money(givenBack)}</b> from their best
          </span>
        )}
        {touchedTp !== null && (
          <span title="MFE reached the take-profit level but the trade exited for another reason (e.g. a close trigger that never saw it at the close)">
            <b className="text-fg">{touchedTp}</b> touched TP intraday without a TP exit
          </span>
        )}
        {touchedSl !== null && (
          <span title="MAE reached the stop-loss level but the trade exited for another reason">
            <b className="text-fg">{touchedSl}</b> touched SL without a stop exit
          </span>
        )}
      </div>
    </div>
  )
}

function Histogram({ data, which }: { data: Excursions; which: 'mae' | 'mfe' }) {
  const pal = usePalette()
  const phone = useIsPhone()
  const option = useMemo<ChartOption>(() => {
    const xs = data.trades.map((e) => ({ v: (which === 'mae' ? e.mae_pct : e.mfe_pct) ?? 0, win: e.pnl > 0 }))
    const abs = xs.map((x) => Math.abs(x.v)).sort((a, b) => a - b)
    const p95 = abs[Math.floor(abs.length * 0.95)] ?? 0
    const step = p95 > 4 ? 0.5 : p95 > 1.5 ? 0.25 : 0.1
    const nb = Math.max(1, Math.min(20, Math.ceil(p95 / step) + 1))
    const labels = Array.from({ length: nb }, (_, i) => (i === nb - 1 ? `≥${pct(i * step, 0)}` : pct(i * step, 0)))
    const win = new Array(nb).fill(0)
    const loss = new Array(nb).fill(0)
    xs.forEach((x) => {
      const i = Math.min(nb - 1, Math.floor(Math.abs(x.v) / step + 1e-9))
      if (x.win) win[i]++
      else loss[i]++
    })
    const b = baseOption(pal, phone)
    return {
      ...b,
      grid: { ...b.grid, top: 24, bottom: 20 },
      legend: { ...b.legend, data: ['winners', 'losers'] },
      tooltip: { ...b.tooltip, trigger: 'axis' },
      xAxis: { type: 'category', data: labels, ...axisStyle(pal, phone), name: which === 'mae' ? 'went against you by' : 'was ever up by', nameLocation: 'middle', nameGap: 22, nameTextStyle: { color: pal.faint, fontSize: 10 } },
      yAxis: { type: 'value', minInterval: 1, ...axisStyle(pal, phone) },
      series: [
        { name: 'winners', type: 'bar', stack: 'n', data: win, itemStyle: { color: pal.pos, borderRadius: 2 }, barMaxWidth: 26 },
        { name: 'losers', type: 'bar', stack: 'n', data: loss, itemStyle: { color: pal.neg, borderRadius: 2 }, barMaxWidth: 26 },
      ],
    }
  }, [data, which, pal, phone])
  return (
    <div className="min-w-0 rounded-lg border border-line bg-panel-2 px-1 pt-2">
      <div className="px-2 text-xs font-medium text-muted">
        {which === 'mae' ? 'MAE: how far against you (% of premium)' : 'MFE: how far in your favour (% of premium)'}
      </div>
      <EChart option={option} height={phone ? 170 : 190} />
    </div>
  )
}
