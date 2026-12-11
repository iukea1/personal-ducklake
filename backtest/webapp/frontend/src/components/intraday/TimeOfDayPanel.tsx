import { useMemo, useState } from 'react'
import { money, num, pct, smoney } from '../../lib/format'
import type { BaseRun } from '../../types'
import { baseOption, EChart, useIsPhone, usePalette, type ChartOption } from '../EChart'
import { Banner, Button, Card, CardHeader, Chip, cx, Icon, Select, Spinner, Toggle } from '../ui'
import { optionsConfig, runKind, type Coverage } from './api'
import { cellKey, useTod, type TodGrid } from './todStore'

/* Time-of-day heatmap: the run's options settings in minute mode (fill_resolution 'minute') over an entry_time x
   exit_time grid, restricted to the range with minute bars, through the sweep endpoints; final equity / Sharpe / fill
   vs the daily close per cell, against one daily-close run over the same range. */

type Metric = 'final_equity' | 'sharpe' | 'minute_entry_edge' | 'minute_exit_edge' | 'minute_fill_edge' | 'max_drawdown' | 'minute_fill_coverage' | 'trades'

const METRICS: { value: Metric; label: string; fmt: (v: number) => string; diverge?: 'ref' | 'zero'; hint: string }[] = [
  { value: 'final_equity', label: 'Final equity', fmt: (v) => money(v), diverge: 'ref', hint: 'colour: vs the daily-close run over the same range' },
  { value: 'sharpe', label: 'Sharpe', fmt: (v) => num(v), diverge: 'ref', hint: 'colour: vs the daily-close run' },
  { value: 'minute_entry_edge', label: 'Entry fill vs daily close ($/sh)', fmt: (v) => smoney(v, 3).replace('$', '$'), diverge: 'zero', hint: '+ = the minute entry fill was better than that session’s close (mean per position, per share)' },
  { value: 'minute_exit_edge', label: 'Exit fill vs daily close ($/sh)', fmt: (v) => smoney(v, 3), diverge: 'zero', hint: '+ = scheduled exits filled better than the close (TP / SL exits fill at their level, not counted)' },
  { value: 'minute_fill_edge', label: 'Fill edge vs close ($ total)', fmt: (v) => smoney(v), diverge: 'zero', hint: 'Σ (fill − close) × contracts × 100 over minute entries and scheduled exits, + = better' },
  { value: 'max_drawdown', label: 'Max drawdown', fmt: (v) => pct(v, 1), diverge: 'ref', hint: 'colour: vs the daily-close run' },
  { value: 'minute_fill_coverage', label: 'Minute fill coverage', fmt: (v) => pct(v, 0), hint: 'minute fills / (minute fills + daily-close fallbacks)' },
  { value: 'trades', label: 'Trades', fmt: (v) => String(v), hint: '' },
]

const days = (a: string, b: string) => Math.max(1, (Date.parse(b) - Date.parse(a)) / 864e5)

export function TimeOfDayPanel({ run, cov }: { run: BaseRun; cov: Coverage | null }) {
  const grid = useTod((s) => s.grids[run.id])
  const runGrid = useTod((s) => s.run)
  const cancel = useTod((s) => s.cancel)
  const oc = optionsConfig(run)
  const times = cov?.time_grid ?? ['09:45', '10:00', '10:30', '11:30', '13:00', '14:30', '15:30', '15:45']
  const [entries, setEntries] = useState<string[]>(grid?.entries ?? ['09:45', '11:30', '15:30'])
  const [exits, setExits] = useState<string[]>(grid?.exits ?? ['10:30', '13:00', '15:45'])
  const runStart = cov?.run_start ?? (oc?.start as string)
  const runEnd = cov?.run_end ?? (oc?.end as string)
  const [start, setStart] = useState<string>(grid?.start ?? cov?.suggested?.start ?? runStart)
  const [end, setEnd] = useState<string>(grid?.end ?? cov?.suggested?.end ?? runEnd)
  const hasLevels = !!(oc?.take_profit_pct || oc?.stop_loss_pct || oc?.trailing_stop_pct)
  const [triggers, setTriggers] = useState<boolean>(grid?.triggers ?? (oc?.fill_resolution === 'minute' ? !!oc?.intraday_triggers : hasLevels))
  const running = grid?.status === 'running'
  if (!oc) return null

  const scheduledExit = (oc.exit_sessions_before_expiry as number) > 0 || oc.exit_at_dte !== null || !!oc.max_hold_days
  const cells = entries.length * exits.length
  const isMinute = oc.fill_resolution === 'minute'
  // warm minute-mode SPY runs (docs/DEBUGGING.md §4n): ~0.6 s for 3 months, ~1.4 s for 2 years, ~1.6x with minute
  // TP / SL; portfolio runs add the sleeve. The run's own seconds include a cold first load, so they only cap it.
  const sessions = (days(start, end) * 252) / 365
  const model = (0.35 + 0.0035 * sessions) * (triggers ? 1.6 : 1) * (runKind(run) === 'portfolio' ? 1.5 : 1)
  const frac = Math.min(1, days(start, end) / days(runStart, runEnd))
  const perCell = Math.min(model, Math.max(0.3, run.seconds * frac * (isMinute ? 1 : 3)))
  const estimate = cells * perCell + perCell / 2
  const outside = cov?.suggested && (start < cov.suggested.start || end > cov.suggested.end)

  const toggle = (xs: string[], x: string, set: (v: string[]) => void) =>
    set(xs.includes(x) ? xs.filter((y) => y !== x) : [...xs, x].sort())

  return (
    <Card>
      <CardHeader
        title="Time of day"
        sub="Re-runs this strategy in minute mode for every entry × exit time: entries fill at the first 1-minute trade at or after entry_time, scheduled exits at exit_time"
      />
      <div className="flex flex-col gap-3 px-4 pb-4">
        <div className="flex flex-col gap-1.5">
          <div className="text-xs font-medium text-muted">Entry times (ET)</div>
          <div className="flex flex-wrap gap-1.5">
            {times.map((x) => (
              <Chip key={x} active={entries.includes(x)} onClick={() => toggle(entries, x, setEntries)}>
                {x}
                {x === oc.entry_time ? ' · run' : ''}
              </Chip>
            ))}
          </div>
          <div className="text-xs font-medium text-muted">Exit times (ET)</div>
          <div className="flex flex-wrap gap-1.5">
            {times.map((x) => (
              <Chip key={x} active={exits.includes(x)} onClick={() => toggle(exits, x, setExits)}>
                {x}
                {x === oc.exit_time ? ' · run' : ''}
              </Chip>
            ))}
          </div>
        </div>
        <div className="flex flex-wrap items-end gap-3">
          <label className="flex flex-col gap-1 text-xs text-muted">
            From
            <input type="date" value={start} min={runStart} max={end} onChange={(e) => setStart(e.target.value)} className="h-9 rounded-md border border-line bg-panel-2 px-2 text-sm text-fg" />
          </label>
          <label className="flex flex-col gap-1 text-xs text-muted">
            To
            <input type="date" value={end} min={start} max={runEnd} onChange={(e) => setEnd(e.target.value)} className="h-9 rounded-md border border-line bg-panel-2 px-2 text-sm text-fg" />
          </label>
          {cov?.suggested && (start !== cov.suggested.start || end !== cov.suggested.end) && (
            <Button variant="ghost" onClick={() => (setStart(cov.suggested!.start), setEnd(cov.suggested!.end))}>
              <Icon name="reset" className="size-3.5" /> minute range
            </Button>
          )}
          <div className="flex items-center gap-2 text-sm text-fg" title="intraday_triggers: check take profit / stop loss / trailing stop on every 1-minute bar">
            <Toggle checked={triggers} onChange={setTriggers} label="TP / SL on minute bars" />
            <span className={cx(!hasLevels && 'text-faint')}>TP / SL on minute bars{!hasLevels && ' (no levels set)'}</span>
          </div>
        </div>
        <p className="text-xs text-faint">
          Range defaults to the run's range clipped to the months with minute bars for {cov?.roots.join(', ') ?? 'its underlying'}
          {cov?.suggested ? ` (${cov.suggested.start} → ${cov.suggested.end}, ${cov.suggested.months} month${cov.suggested.months === 1 ? '' : 's'})` : ' (none loaded yet)'}; run {runStart} → {runEnd}.
        </p>
        {outside && <Banner>Part of this range has no minute bars: those fills fall back to the daily close (see each cell's coverage).</Banner>}
        {!scheduledExit && (
          <Banner tone="info">
            This strategy has no time-scheduled exit (sessions before expiry, DTE or max hold), so exit_time only ends the minute TP / SL scan on such days: expect the exit columns to match.
          </Banner>
        )}
        <div className="flex flex-wrap items-center gap-3">
          {running ? (
            <Button variant="danger" onClick={() => cancel(run.id)}>
              <Icon name="stop" className="size-3.5" /> Stop after this row
            </Button>
          ) : (
            <Button
              variant="primary"
              disabled={!cells || !start || !end || start > end}
              onClick={() => runGrid(run, { entries, exits, start, end, triggers })}
            >
              <Icon name="play" className="size-3.5" /> Run {entries.length} × {exits.length} grid
            </Button>
          )}
          <span className="text-xs text-muted">
            {cells + 1} backtests ({cells} minute + 1 daily-close reference), one request per entry row · est. ~
            {estimate < 90 ? `${Math.ceil(estimate)} s` : `${(estimate / 60).toFixed(1)} min`} warm (~{num(perCell, 1)} s each over ~{Math.round(sessions)} sessions; this run took {num(run.seconds, 1)} s
            {isMinute ? '' : ' in daily mode'}; a cold server adds ~15 s for the first)
          </span>
        </div>
        {grid && <GridResult run={run} g={grid} runEntry={oc.entry_time as string} runExit={oc.exit_time as string} />}
      </div>
    </Card>
  )
}

function GridResult({ run, g, runEntry, runExit }: { run: BaseRun; g: TodGrid; runEntry: string; runExit: string }) {
  const pal = usePalette()
  const phone = useIsPhone()
  const [metric, setMetric] = useState<Metric>('final_equity')
  const M = METRICS.find((m) => m.value === metric)!
  const vals = useMemo(() => {
    const out: [number, number, number | null][] = []
    g.entries.forEach((e, yi) =>
      g.exits.forEach((x, xi) => {
        const c = g.cells[cellKey(e, x)]
        const v = c ? (c[metric] as number | null | undefined) : undefined
        out.push([xi, yi, v === undefined || v === null ? null : v])
      }),
    )
    return out
  }, [g, metric])
  const best = useMemo(() => {
    let b: { e: string; x: string; v: number } | null = null
    g.entries.forEach((e) =>
      g.exits.forEach((x) => {
        const v = g.cells[cellKey(e, x)]?.final_equity
        if (v !== null && v !== undefined && (!b || v > b.v)) b = { e, x, v }
      }),
    )
    return b as { e: string; x: string; v: number } | null
  }, [g])
  const option = useMemo<ChartOption>(() => {
    const nums = vals.map((v) => v[2]).filter((v): v is number => v !== null)
    const refV = g.ref ? (g.ref[metric] as number | null | undefined) : null
    let lo = Math.min(...nums)
    let hi = Math.max(...nums)
    let colors = [pal.panel, pal.accent]
    if (M.diverge) {
      const mid = M.diverge === 'zero' ? 0 : (refV ?? (lo + hi) / 2)
      const span = Math.max(Math.abs(hi - mid), Math.abs(mid - lo), 1e-9)
      lo = mid - span
      hi = mid + span
      colors = metric === 'max_drawdown' ? [pal.neg, pal.panel, pal.pos] : [pal.neg, pal.panel, pal.pos]
    }
    if (!nums.length) {
      lo = 0
      hi = 1
    }
    const b = baseOption(pal, phone)
    return {
      ...b,
      grid: { left: 4, right: 4, top: 22, bottom: 4, containLabel: true },
      tooltip: {
        ...b.tooltip,
        trigger: 'item',
        formatter: (p: { value: [number, number, number | null] }) => {
          const e = g.entries[p.value[1]]
          const x = g.exits[p.value[0]]
          const c = g.cells[cellKey(e, x)]
          if (!c) return `entry ${e} · exit ${x}: pending`
          const r = g.ref
          return `<b>entry ${e} · exit ${x} ET</b><br/>final equity <b>${money(c.final_equity)}</b>${r?.final_equity ? ` (${smoney((c.final_equity ?? 0) - r.final_equity)} vs daily close)` : ''}<br/>Sharpe ${num(c.sharpe)} · max DD ${pct(c.max_drawdown, 1)} · ${c.trades} trades · win ${pct(c.win_rate, 0)}<br/>entry fill vs close ${smoney(c.minute_entry_edge, 3)}/sh · exit ${smoney(c.minute_exit_edge, 3)}/sh · edge ${smoney(c.minute_fill_edge)}<br/>minute fills ${c.minute_fills ?? 0} · fallbacks ${c.minute_fallbacks ?? 0} (coverage ${pct(c.minute_fill_coverage, 0)}) · TP/SL minute exits ${c.minute_trigger_exits ?? 0}`
        },
      },
      xAxis: { type: 'category', data: g.exits, position: 'top', axisLine: { show: false }, axisTick: { show: false }, axisLabel: { color: pal.muted } },
      yAxis: { type: 'category', data: g.entries, inverse: true, axisLine: { show: false }, axisTick: { show: false }, axisLabel: { color: pal.muted } },
      visualMap: { show: false, min: lo, max: hi === lo ? lo + 1 : hi, calculable: false, inRange: { color: colors }, dimension: 2 },
      series: [
        {
          type: 'heatmap',
          data: vals.map((v) => ({
            value: v[2] === null ? [v[0], v[1], '-'] : v,
            ...(g.entries[v[1]] === runEntry && g.exits[v[0]] === runExit ? { itemStyle: { borderColor: pal.text, borderWidth: 2 } } : {}),
          })),
          label: {
            show: true,
            color: pal.text,
            fontSize: phone ? 9 : 11,
            formatter: (p: { value: [number, number, number | string] }) => (typeof p.value[2] === 'number' ? M.fmt(p.value[2]) : g.status === 'running' ? '…' : '—'),
          },
          itemStyle: { borderColor: pal.panel, borderWidth: 2, borderRadius: 4 },
          emphasis: { itemStyle: { borderColor: pal.accent, borderWidth: 1 } },
        },
      ],
    }
  }, [vals, g, metric, M, pal, phone, runEntry, runExit])
  const r = g.ref
  return (
    <div className="flex flex-col gap-2 border-t border-line pt-3">
      <div className="flex flex-wrap items-center gap-2">
        <Select label="Heatmap metric" value={metric} onChange={setMetric} options={METRICS.map((m) => ({ value: m.value, label: m.label }))} className="w-64" />
        <span className="text-xs text-muted">
          {g.status === 'running' ? (
            <span className="inline-flex items-center gap-1.5">
              <Spinner className="size-3.5" /> {g.done} of {g.total} backtests…
            </span>
          ) : g.status === 'error' ? (
            <span className="text-neg">stopped: {g.error}</span>
          ) : (
            `${g.status === 'cancelled' ? 'stopped early · ' : ''}${g.done} backtests in ${num(g.secs, 1)} s`
          )}{' '}
          · {g.start} → {g.end}
          {g.triggers ? ' · TP/SL on minute bars' : ''}
        </span>
      </div>
      <p className="text-xs text-faint">
        rows: entry_time · columns: exit_time (ET){M.hint ? ` · ${M.hint}` : ''}
      </p>
      <EChart option={option} height={Math.max(120, 34 + g.entries.length * (phone ? 34 : 42))} />
      <div className="flex flex-wrap gap-x-5 gap-y-1 text-xs text-muted">
        {r && (
          <span>
            Daily-close fills, same range: <b className="text-fg">{money(r.final_equity)}</b> · Sharpe {num(r.sharpe)} · {r.trades} trades
          </span>
        )}
        {best && (
          <span>
            Best final equity: entry <b className="text-fg">{best.e}</b> / exit <b className="text-fg">{best.x}</b> {money(best.v)}
            {r?.final_equity ? <span className={cx(best.v - r.final_equity >= 0 ? 'text-pos' : 'text-neg')}> ({smoney(best.v - r.final_equity)} vs close)</span> : null}
          </span>
        )}
        <span className="text-faint">outlined: the run's own entry / exit time · {run.id}</span>
      </div>
    </div>
  )
}
