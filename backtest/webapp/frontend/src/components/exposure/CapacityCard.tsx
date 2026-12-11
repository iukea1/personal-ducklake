import { useEffect, useMemo, useState } from 'react'
import { ApiError } from '../../api'
import { int, kmoney, money, num, pct, signClass, spct } from '../../lib/format'
import { useElapsed } from '../RunButton'
import { axisStyle, baseOption, EChart, useIsPhone, usePalette, type ChartOption } from '../EChart'
import { Banner, Button, Card, CardHeader, cx, Icon, Select, Skeleton, Spinner } from '../ui'
import { useCapacity } from './capacityStore'
import { exposureApi, halfReturn, type CapacityPlan, type CapacityRow } from './exposureApi'

/* Capacity curve: the run's config re-run at increasing starting capital with a 10% volume cap and the calibrated
   square-root impact (GET /api/runs/{id}/capacity for the plan; the points go through the sweep endpoints). */

const POINTS = ['5', '8', '12'] as const

export function CapacityCard({ runId, capital }: { runId: string; capital: number }) {
  const [n, setN] = useState<(typeof POINTS)[number]>('8')
  const [plan, setPlan] = useState<CapacityPlan | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const curve = useCapacity((s) => s.curves[runId])
  const start = useCapacity((s) => s.start)
  const stop = useCapacity((s) => s.stop)

  useEffect(() => {
    const ctrl = new AbortController()
    setErr(null)
    exposureApi
      .capacityPlan(runId, Number(n), ctrl.signal)
      .then(setPlan)
      .catch((e) => {
        if ((e as Error).name !== 'AbortError') setErr(e instanceof ApiError ? e.message : String(e))
      })
    return () => ctrl.abort()
  }, [runId, n])

  const shown = curve?.plan ?? plan
  const running = !!curve?.running
  return (
    <Card>
      <CardHeader
        title="Capacity curve"
        sub="Capacity under a square-root impact model calibrated from minute bars; no quote data yet."
        right={
          <div className="flex items-center gap-2">
            <Select label="Points" value={n} onChange={setN} options={POINTS.map((p) => ({ value: p, label: `${p} points` }))} className="w-28" />
            {running ? (
              <Button variant="subtle" onClick={() => stop(runId)}>
                <Icon name="stop" /> Stop
              </Button>
            ) : (
              <Button variant="primary" disabled={!plan} onClick={() => plan && start(runId, plan)}>
                <Icon name="play" /> {curve?.rows.length ? 'Run again' : `Run ${plan?.points.length ?? ''} backtests`}
              </Button>
            )}
          </div>
        }
      />
      {err && (
        <div className="px-4 pb-4">
          <Banner tone="warn">{err}</Banner>
        </div>
      )}
      {!err && !shown && (
        <div className="px-4 pb-4">
          <Skeleton className="h-24" />
        </div>
      )}
      {shown && <PlanSummary plan={shown} capital={capital} />}
      {curve && <Progress runId={runId} />}
      {curve && curve.rows.length > 0 && <CurveCharts rows={curve.rows} plan={curve.plan} capital={capital} />}
      {shown && (
        <details className="px-4 pb-4 text-xs text-muted">
          <summary className="cursor-pointer text-faint hover:text-fg">Assumptions</summary>
          <ul className="mt-1 list-disc space-y-1 pl-4">
            {shown.assumptions.map((a) => (
              <li key={a}>{a}</li>
            ))}
            <li>
              Range: {shown.range}. The smallest point is the “small account”; the marker is the capital where CAGR falls to half of it
              (interpolated in log capital).
            </li>
          </ul>
        </details>
      )}
    </Card>
  )
}

function PlanSummary({ plan, capital }: { plan: CapacityPlan; capital: number }) {
  const f = plan.frictions
  const per = Object.entries(f.by_symbol)
  const classes = [...new Set(per.map(([, v]) => v.class))]
  const runF = plan.run_frictions
  return (
    <div className="flex flex-col gap-2 px-4 pb-3 text-xs text-muted">
      <div className="flex flex-wrap gap-1">
        {plan.points.map((p) => (
          <span key={p} className={cx('rounded bg-raised px-1.5 py-0.5 tabular-nums', Math.abs(p - capital) / capital < 0.02 && 'ring-1 ring-accent')}>
            {kmoney(p)}
          </span>
        ))}
      </div>
      <div className="grid gap-1 sm:grid-cols-3">
        <div>
          <span className="text-faint">Volume cap</span>{' '}
          <span className="font-medium text-fg">{pct(f.max_volume_pct, 0)}</span> of the thinnest leg’s bar volume
          {runF.max_volume_pct ? '' : ' (off in the run)'}
        </div>
        <div>
          <span className="text-faint">Impact coef</span> <span className="font-medium text-fg">{num(f.impact_coef, 3)}</span> ({classes.join(' / ')}:{' '}
          {per.map(([s]) => s).slice(0, 6).join(', ')}
          {per.length > 6 ? ` +${per.length - 6}` : ''}){runF.impact_coef ? ` · run used ${num(runF.impact_coef, 3)}` : ''}
        </div>
        <div>
          <span className="text-faint">Cost</span>{' '}
          <span className="font-medium text-fg">
            {plan.estimate.runs} backtests ≈ {num(plan.estimate.seconds, 0)} s
          </span>{' '}
          <span className="text-faint">({plan.estimate.basis})</span>
        </div>
      </div>
      <div className="text-faint">
        Impact source: {f.source}
        {f.note ? ` · ${f.note}` : ''}. Fees ({pct(runF.fee_pct, 1)} of premium) and slippage ({pct(runF.slippage_pct, 2)}) as in the run.
      </div>
    </div>
  )
}

function Progress({ runId }: { runId: string }) {
  const c = useCapacity((s) => s.curves[runId])!
  const secs = useElapsed(c.started, c.running)
  const total = c.plan.points.length
  const took = c.finished ? (c.finished - c.started) / 1000 : secs
  return (
    <div className="px-4 pb-3">
      <div className="mb-1 flex items-center justify-between text-xs text-muted">
        <span className="flex items-center gap-1.5">
          {c.running && <Spinner className="size-3.5" />}
          {c.running
            ? `Point ${Math.min(c.done + 1, total)} of ${total} (${kmoney(c.plan.points[c.done])})…`
            : c.stopped
              ? `Stopped after ${c.done} of ${total} points`
              : c.error
                ? `Failed after ${c.done} of ${total} points`
                : `${c.done} points`}
        </span>
        <span className="tabular-nums">{num(took, 1)} s</span>
      </div>
      <div className="h-1 overflow-hidden rounded-full bg-raised">
        <div className="h-full rounded-full bg-accent transition-all duration-300" style={{ width: `${(100 * c.done) / total}%` }} />
      </div>
      {c.error && (
        <div className="mt-2">
          <Banner tone="error">{c.error}</Banner>
        </div>
      )}
    </div>
  )
}

function CurveCharts({ rows, plan, capital }: { rows: CapacityRow[]; plan: CapacityPlan; capital: number }) {
  const pal = usePalette()
  const phone = useIsPhone()
  const sorted = useMemo(() => [...rows].sort((a, b) => a.value - b.value), [rows])
  const half = useMemo(() => halfReturn(sorted), [sorted])
  const lin = plan.linear_estimate

  const vlines = useMemo(() => {
    const out: object[] = [
      { xAxis: capital, lineStyle: { color: pal.faint, type: 'dotted' }, label: { formatter: `this run ${kmoney(capital)}`, color: pal.faint, fontSize: 10, position: 'insideEndTop' } },
    ]
    if (half?.capital)
      out.push({ xAxis: half.capital, lineStyle: { color: pal.neg, type: 'dashed', width: 1.4 }, label: { formatter: `½ return ${kmoney(half.capital)}`, color: pal.neg, fontSize: 10, position: 'insideEndBottom' } })
    if (lin?.p5)
      out.push({ xAxis: lin.p5, lineStyle: { color: pal.warn, type: 'dotted' }, label: { formatter: `linear p5 ${kmoney(lin.p5)}`, color: pal.warn, fontSize: 10, position: 'insideMiddleTop' } })
    return out
  }, [capital, half, lin, pal])

  const x = useMemo(() => {
    const lo = Math.min(sorted[0].value, capital, half?.capital ?? Infinity) / 1.3
    const hi = Math.max(plan.points[plan.points.length - 1], sorted[sorted.length - 1].value) * 1.3
    return {
      type: 'log',
      min: lo,
      max: hi,
      name: 'Starting capital (log)',
      nameLocation: 'middle',
      nameGap: 24,
      nameTextStyle: { color: pal.faint },
      ...axisStyle(pal),
      axisLabel: { color: pal.faint, formatter: (v: number) => kmoney(v), showMinLabel: false, showMaxLabel: false },
    }
  }, [sorted, plan, capital, half, pal])

  const ret = useMemo<ChartOption>(() => {
    const b = baseOption(pal, phone)
    return {
      ...b,
      grid: { ...b.grid, bottom: 26 },
      tooltip: {
        ...b.tooltip,
        trigger: 'axis',
        formatter: (ps: { seriesName: string; value: [number, number | null]; color: string }[]) =>
          ps.length
            ? `${money(ps[0].value[0])}<br/>` +
              ps.map((p) => `<span style="color:${p.color}">●</span> ${p.seriesName}: <b>${p.seriesName === 'Sharpe' ? num(p.value[1]) : spct(p.value[1])}</b>`).join('<br/>')
            : '',
      },
      legend: { ...b.legend, data: ['CAGR', 'Sharpe'] },
      xAxis: x,
      yAxis: [
        { type: 'value', ...axisStyle(pal, phone), axisLabel: { color: pal.faint, formatter: (v: number) => pct(v, 0) } },
        { type: 'value', ...axisStyle(pal, phone), splitLine: { show: false }, axisLabel: { color: pal.faint, formatter: (v: number) => num(v, 1) } },
      ],
      series: [
        {
          name: 'CAGR',
          type: 'line',
          data: sorted.map((r) => [r.value, r.cagr]),
          symbolSize: 7,
          lineStyle: { width: 2, color: pal.accent },
          itemStyle: { color: pal.accent },
          markLine: { symbol: 'none', silent: true, data: vlines },
        },
        { name: 'Sharpe', type: 'line', yAxisIndex: 1, data: sorted.map((r) => [r.value, r.sharpe]), symbolSize: 6, lineStyle: { width: 1.5, color: pal.series[1] }, itemStyle: { color: pal.series[1] } },
      ],
    }
  }, [sorted, x, vlines, pal, phone])

  const pf = plan.kind === 'portfolio'
  const impName = pf ? 'Impact cost / options P&L before impact' : 'Impact cost / P&L before impact'
  const fr = useMemo<ChartOption>(() => {
    const b = baseOption(pal, phone)
    return {
      ...b,
      grid: { ...b.grid, bottom: 26 },
      tooltip: {
        ...b.tooltip,
        trigger: 'axis',
        formatter: (ps: { seriesName: string; value: [number, number | null]; color: string }[]) =>
          ps.length ? `${money(ps[0].value[0])}<br/>` + ps.map((p) => `<span style="color:${p.color}">●</span> ${p.seriesName}: <b>${pct(p.value[1], 1)}</b>`).join('<br/>') : '',
      },
      legend: { ...b.legend, data: ['Contracts capped by volume', impName, 'Avg participation'] },
      xAxis: x,
      yAxis: { type: 'value', min: 0, ...axisStyle(pal, phone), axisLabel: { color: pal.faint, formatter: (v: number) => pct(v, 0) } },
      series: [
        { name: 'Contracts capped by volume', type: 'line', data: sorted.map((r) => [r.value, r.capped_share ?? 0]), symbolSize: 6, lineStyle: { width: 2, color: pal.warn }, itemStyle: { color: pal.warn }, areaStyle: { color: pal.warn, opacity: 0.08 } },
        { name: impName, type: 'line', data: sorted.map((r) => [r.value, pf ? (r.impact_share_options ?? null) : r.impact_share]), symbolSize: 6, lineStyle: { width: 2, color: pal.neg }, itemStyle: { color: pal.neg } },
        { name: 'Avg participation', type: 'line', data: sorted.map((r) => [r.value, r.avg_fill_volume_share]), symbolSize: 5, lineStyle: { width: 1, color: pal.series[2], type: 'dashed' }, itemStyle: { color: pal.series[2] } },
      ],
    }
  }, [sorted, x, pal, phone, pf, impName])

  return (
    <div className="flex flex-col gap-1 pb-3">
      <div className="flex flex-wrap gap-x-4 gap-y-1 px-4 text-xs text-muted">
        <span>
          Small account ({kmoney(sorted[0].value)}): CAGR <span className="font-medium text-fg">{spct(sorted[0].cagr)}</span>
        </span>
        <span>
          {half === null
            ? 'Half-return capital: n/a (the smallest account does not make money)'
            : half.capital
              ? <>Return halves at <span className="font-medium text-neg">{kmoney(half.capital)}</span> ({num(half.capital / capital, 1)}× this run’s capital)</>
              : <>Return stays above half ({spct(half.ref / 2)}) up to {kmoney(sorted[sorted.length - 1].value)}</>}
        </span>
        {lin?.p5 ? <span>Linear estimate (10% of bar volume, binding p5): {kmoney(lin.p5)} · median {kmoney(lin.median)}</span> : null}
      </div>
      <div className="px-2">
        <EChart option={ret} height={phone ? 230 : 270} />
      </div>
      <div className="px-2">
        <EChart option={fr} height={phone ? 190 : 210} />
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-xs tabular-nums" aria-label="Capacity points">
          <thead>
            <tr className="border-b border-line text-faint">
              {['Capital', 'CAGR', 'Sharpe', 'Max DD', 'Trades', 'Units traded', 'Capped', 'Avg particip.', 'Impact $', 'Impact / P&L', ...(pf ? ['Impact / opt. P&L'] : []), 'Final equity', 'Time'].map((h, i) => (
                <th key={h} className={cx('px-2 py-1.5 font-medium whitespace-nowrap', i === 0 ? 'pl-4 text-left' : 'text-right')}>
                  {h}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {sorted.map((r) => (
              <tr key={r.value} className="border-b border-line last:border-0">
                <td className="px-2 py-1 pl-4 font-medium text-fg">{kmoney(r.value)}</td>
                <td className={cx('px-2 py-1 text-right', signClass(r.cagr))}>{spct(r.cagr)}</td>
                <td className="px-2 py-1 text-right">{num(r.sharpe)}</td>
                <td className="px-2 py-1 text-right text-neg">{pct(r.max_drawdown, 1)}</td>
                <td className="px-2 py-1 text-right">{int(r.trades)}</td>
                <td className="px-2 py-1 text-right">{int(r.units_traded)}</td>
                <td className="px-2 py-1 text-right">
                  {pct(r.capped_share, 1)} <span className="text-faint">({int(r.contracts_capped)})</span>
                </td>
                <td className="px-2 py-1 text-right">{pct(r.avg_fill_volume_share, 1)}</td>
                <td className="px-2 py-1 text-right">{money(r.impact_cost)}</td>
                <td className="px-2 py-1 text-right">{pct(r.impact_share, 1)}</td>
                {pf && <td className="px-2 py-1 text-right">{pct(r.impact_share_options, 1)}</td>}
                <td className="px-2 py-1 text-right">{kmoney(r.final_equity)}</td>
                <td className="px-2 py-1 text-right text-faint">{num(r.seconds, 1)}s</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}
