import { useMemo } from 'react'
import { kmoney, money, MONTHS, pct, shortDate, signClass, spct } from '../../lib/format'
import { benchName, runCapital } from '../../lib/portfolio'
import type { AnyRun } from '../../types'
import { axisStyle, baseOption, EChart, useIsPhone, usePalette, type ChartOption } from '../EChart'
import { Card, CardHeader, cx } from '../ui'

export const STOP_RE = /stop|margin call|liquidat/i

export function EquityTab({ run }: { run: AnyRun }) {
  return (
    <div className="flex flex-col gap-4">
      <Card>
        <CardHeader
          title="Equity"
          sub={`Strategy vs ${benchName(run)} total return, both from ${kmoney(runCapital(run))}.${run.trades.length ? ' Red marks: stop-outs and liquidations.' : ''}`}
        />
        <EquityCharts run={run} />
      </Card>
      <div className="grid gap-4 xl:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
        <Card>
          <CardHeader title="Monthly returns" />
          <MonthlyHeatmap run={run} />
        </Card>
        <Card>
          <CardHeader title="By year" />
          <YearlyTable run={run} />
        </Card>
      </div>
    </div>
  )
}

function EquityCharts({ run }: { run: AnyRun }) {
  const pal = usePalette()
  const phone = useIsPhone()
  const group = `eq-${run.id}`
  const { equity, drawdown } = useMemo(() => {
    const d = run.series.date
    const idx = new Map(d.map((x, i) => [x, i]))
    const stops = run.trades
      .filter((t) => t.exit_date && STOP_RE.test(t.exit_reason))
      .map((t) => {
        const i = idx.get(t.exit_date as string)
        return i === undefined ? null : { value: [t.exit_date, run.series.equity[i]], reason: t.exit_reason, pnl: t.pnl }
      })
      .filter(Boolean) as { value: [string, number]; reason: string; pnl: number }[]
    const b = baseOption(pal, phone)
    const zoom = [
      { type: 'inside', start: 0, end: 100 },
      ...(phone
        ? []
        : [
            {
              type: 'slider',
              height: 18,
              bottom: 4,
              borderColor: pal.border,
              fillerColor: pal.accentSoft,
              dataBackground: { lineStyle: { color: pal.faint }, areaStyle: { color: pal.grid } },
              handleStyle: { color: pal.panel, borderColor: pal.accent },
              moveHandleStyle: { color: pal.border },
              textStyle: { color: pal.faint },
              labelFormatter: (_: number, v: string) => shortDate(v),
            },
          ]),
    ]
    const equity: ChartOption = {
      ...b,
      grid: { ...b.grid, bottom: phone ? 8 : 34 },
      tooltip: {
        ...b.tooltip,
        valueFormatter: (v: number) => money(v),
      },
      legend: { ...b.legend, data: ['Strategy', benchName(run), ...(stops.length ? ['Stop-outs'] : [])] },
      xAxis: { type: 'category', data: d, boundaryGap: false, ...axisStyle(pal), splitLine: { show: false },
        axisLabel: { color: pal.faint, hideOverlap: true, formatter: (v: string) => shortDate(v) } },
      yAxis: { type: 'value', scale: true, ...axisStyle(pal, phone), axisLabel: { color: pal.faint, formatter: kmoney } },
      dataZoom: zoom,
      series: [
        {
          name: 'Strategy',
          type: 'line',
          data: run.series.equity,
          showSymbol: false,
          lineStyle: { width: 2, color: pal.accent },
          itemStyle: { color: pal.accent },
          areaStyle: {
            color: {
              type: 'linear', x: 0, y: 0, x2: 0, y2: 1,
              colorStops: [{ offset: 0, color: pal.accentSoft }, { offset: 1, color: 'transparent' }],
            },
          },
          z: 3,
        },
        {
          name: benchName(run),
          type: 'line',
          data: run.series.benchmark,
          showSymbol: false,
          lineStyle: { width: 1.3, color: pal.bench, type: 'dashed' },
          itemStyle: { color: pal.bench },
        },
        ...(stops.length
          ? [
              {
                name: 'Stop-outs',
                type: 'scatter',
                data: stops,
                symbol: 'triangle',
                symbolRotate: 180,
                symbolSize: 9,
                itemStyle: { color: pal.neg },
                z: 5,
                tooltip: {
                  trigger: 'item',
                  formatter: (p: { data: { value: [string, number]; reason: string; pnl: number } }) =>
                    `${shortDate(p.data.value[0])}<br/>${p.data.reason}: <b style="color:${pal.neg}">${money(p.data.pnl)}</b>`,
                },
              },
            ]
          : []),
      ],
    }
    const drawdown: ChartOption = {
      ...b,
      grid: { ...b.grid, top: 28 },
      tooltip: { ...b.tooltip, valueFormatter: (v: number) => pct(v, 1) },
      legend: { ...b.legend, data: ['Strategy', benchName(run)] },
      xAxis: { type: 'category', data: d, boundaryGap: false, ...axisStyle(pal), splitLine: { show: false },
        axisLabel: { color: pal.faint, hideOverlap: true, formatter: (v: string) => shortDate(v) } },
      yAxis: { type: 'value', max: 0, ...axisStyle(pal, phone), axisLabel: { color: pal.faint, formatter: (v: number) => pct(v, 0) } },
      dataZoom: [{ type: 'inside', start: 0, end: 100 }],
      series: [
        {
          name: 'Strategy',
          type: 'line',
          data: run.series.drawdown,
          showSymbol: false,
          lineStyle: { width: 1.2, color: pal.neg },
          itemStyle: { color: pal.neg },
          areaStyle: { color: pal.neg, opacity: 0.15 },
        },
        {
          name: benchName(run),
          type: 'line',
          data: run.series.bench_drawdown,
          showSymbol: false,
          lineStyle: { width: 1.1, color: pal.bench, type: 'dashed' },
          itemStyle: { color: pal.bench },
        },
      ],
    }
    return { equity, drawdown }
  }, [run, pal, phone])
  return (
    <div className="px-2 pb-3">
      <EChart option={equity} height={phone ? 260 : 380} group={group} />
      <div className="mt-1 border-t border-line pt-2">
        <div className="px-2 text-xs font-medium text-muted">Drawdown</div>
        <EChart option={drawdown} height={phone ? 150 : 180} group={group} />
      </div>
    </div>
  )
}

function MonthlyHeatmap({ run }: { run: AnyRun }) {
  const pal = usePalette()
  const phone = useIsPhone()
  const option = useMemo<ChartOption>(() => {
    const years = [...new Set(run.monthly.map((m) => m.year))].sort()
    const data = run.monthly
      .filter((m) => m.ret !== null)
      .map((m) => [m.month - 1, years.indexOf(m.year), m.ret as number])
    const absMax = Math.max(0.02, ...data.map((d) => Math.abs(d[2])))
    const lim = Math.min(absMax, 0.08)
    const b = baseOption(pal, phone)
    return {
      ...b,
      grid: { left: 4, right: 4, top: 4, bottom: 4, containLabel: true },
      tooltip: {
        ...b.tooltip,
        trigger: 'item',
        formatter: (p: { value: [number, number, number] }) =>
          `${MONTHS[p.value[0]]} ${years[p.value[1]]}: <b>${spct(p.value[2])}</b>`,
      },
      xAxis: {
        type: 'category',
        data: phone ? MONTHS.map((m) => m[0]) : MONTHS,
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: { color: pal.faint },
        splitArea: { show: false },
        position: 'top',
      },
      yAxis: {
        type: 'category',
        data: years.map(String),
        inverse: true,
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: { color: pal.muted },
      },
      visualMap: {
        show: false,
        min: -lim,
        max: lim,
        calculable: false,
        inRange: { color: [pal.neg, pal.panel, pal.pos] },
      },
      series: [
        {
          type: 'heatmap',
          data,
          label: {
            show: true,
            color: pal.text,
            fontSize: phone ? 9 : 11,
            formatter: (p: { value: [number, number, number] }) =>
              phone ? (p.value[2] * 100).toFixed(1) : spct(p.value[2], 1),
          },
          itemStyle: { borderColor: pal.panel, borderWidth: 2, borderRadius: 4 },
          emphasis: { itemStyle: { borderColor: pal.accent, borderWidth: 1 } },
        },
      ],
    }
  }, [run, pal, phone])
  const nYears = new Set(run.monthly.map((m) => m.year)).size
  return (
    <div className="px-2 pb-3">
      <EChart option={option} height={Math.max(90, 26 + nYears * (phone ? 30 : 36))} />
    </div>
  )
}

function YearlyTable({ run }: { run: AnyRun }) {
  return (
    <div className="overflow-x-auto px-4 pb-4">
      <table className="w-full text-sm tabular-nums">
        <thead>
          <tr className="text-left text-xs text-faint">
            <th className="py-1.5 font-medium">Year</th>
            <th className="py-1.5 text-right font-medium">Strategy</th>
            <th className="py-1.5 text-right font-medium">{benchName(run)}</th>
            <th className="py-1.5 text-right font-medium">Diff</th>
          </tr>
        </thead>
        <tbody>
          {run.yearly.map((y) => {
            const diff = y.ret !== null && y.bench !== null ? y.ret - y.bench : null
            return (
              <tr key={y.year} className="border-t border-line">
                <td className="py-2 text-muted">{y.year}</td>
                <td className={cx('py-2 text-right font-medium', signClass(y.ret))}>{spct(y.ret)}</td>
                <td className="py-2 text-right text-muted">{spct(y.bench)}</td>
                <td className={cx('py-2 text-right', signClass(diff))}>{spct(diff)}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
      <p className="mt-2 text-xs text-faint">Partial first and last years.</p>
    </div>
  )
}
