import { useMemo } from 'react'
import { kmoney, money, pct, shortDate, smoney } from '../../lib/format'
import { MARGIN_LABEL } from '../../lib/fields'
import type { Run } from '../../types'
import { axisStyle, baseOption, EChart, useIsPhone, usePalette, type ChartOption } from '../EChart'
import { Card, CardHeader } from '../ui'

export function RiskTab({ run }: { run: Run }) {
  const pal = usePalette()
  const phone = useIsPhone()
  const c = run.config
  const { bp, req, scatter } = useMemo(() => {
    const b = baseOption(pal, phone)
    const x = {
      type: 'category',
      data: run.series.date,
      boundaryGap: false,
      ...axisStyle(pal),
      splitLine: { show: false },
      axisLabel: { color: pal.faint, hideOverlap: true, formatter: (v: string) => shortDate(v) },
    }
    const bp: ChartOption = {
      ...b,
      grid: { ...b.grid },
      tooltip: { ...b.tooltip, valueFormatter: (v: number) => pct(v, 1) },
      legend: { show: false },
      xAxis: x,
      yAxis: {
        type: 'value',
        min: 0,
        max: (v: { max: number }) => Math.max(1.1, Math.ceil(v.max * 10) / 10),
        ...axisStyle(pal),
        axisLabel: { color: pal.faint, formatter: (v: number) => pct(v, 0) },
      },
      dataZoom: [{ type: 'inside' }],
      series: [
        {
          name: 'Requirement / equity',
          type: 'line',
          data: run.series.bp_util,
          showSymbol: false,
          step: 'end',
          lineStyle: { width: 1.3, color: pal.accent },
          itemStyle: { color: pal.accent },
          areaStyle: { color: pal.accent, opacity: 0.15 },
          markLine: {
            symbol: 'none',
            silent: true,
            data: [
              ...(c.max_bp_util < 0.999
                ? [
                    {
                      yAxis: c.max_bp_util,
                      lineStyle: { color: pal.warn, type: 'dashed' },
                      label: { formatter: `Entry cap ${pct(c.max_bp_util, 0)}`, color: pal.warn, position: 'insideEndTop', fontSize: 10 },
                    },
                  ]
                : []),
              {
                yAxis: 1,
                lineStyle: { color: pal.neg, type: 'solid' },
                label: {
                  formatter: c.max_bp_util < 0.999 ? 'Margin call 100%' : 'Entry cap = margin call 100%',
                  color: pal.neg,
                  position: 'insideEndTop',
                  fontSize: 10,
                },
              },
            ],
          },
        },
      ],
    }
    const req: ChartOption = {
      ...b,
      tooltip: { ...b.tooltip, valueFormatter: (v: number) => money(v) },
      legend: { ...b.legend, data: ['Equity', 'Requirement'] },
      xAxis: x,
      yAxis: { type: 'value', ...axisStyle(pal, phone), axisLabel: { color: pal.faint, formatter: kmoney } },
      dataZoom: [{ type: 'inside' }],
      series: [
        { name: 'Equity', type: 'line', data: run.series.equity, showSymbol: false, lineStyle: { width: 1.6, color: pal.accent }, itemStyle: { color: pal.accent } },
        {
          name: 'Requirement',
          type: 'line',
          data: run.series.margin,
          showSymbol: false,
          step: 'end',
          lineStyle: { width: 1.2, color: pal.warn },
          itemStyle: { color: pal.warn },
          areaStyle: { color: pal.warn, opacity: 0.12 },
        },
      ],
    }
    const reasons = [...new Set(run.trades.map((t) => t.exit_reason))]
    const scatter: ChartOption = {
      ...b,
      grid: { ...b.grid, bottom: 22, top: phone ? 8 + 18 * Math.ceil(reasons.length / 2) : 36 },
      tooltip: {
        ...b.tooltip,
        trigger: 'item',
        formatter: (p: { data: [number, number, number]; seriesName: string }) => {
          const t = run.trades[p.data[2]]
          return `#${t.id} ${shortDate(t.entry_date)} · ${t.legs}<br/>margin ${money(t.margin_at_entry)} · P&L <b style="color:${t.pnl >= 0 ? pal.pos : pal.neg}">${smoney(t.pnl)}</b><br/>${p.seriesName}`
        },
      },
      legend: { ...b.legend, type: 'scroll', left: 0, right: 0, icon: 'circle', itemWidth: 8, itemHeight: 8 },
      xAxis: {
        type: 'value',
        name: 'Margin at entry',
        nameLocation: 'middle',
        nameGap: 26,
        nameTextStyle: { color: pal.faint },
        scale: true,
        ...axisStyle(pal),
        axisLabel: { color: pal.faint, formatter: kmoney },
      },
      yAxis: {
        type: 'value',
        ...axisStyle(pal, phone),
        axisLabel: { color: pal.faint, formatter: (v: number) => smoney(v) },
      },
      series: reasons.map((r, i) => ({
        name: r,
        type: 'scatter',
        symbolSize: 8,
        itemStyle: { color: pal.series[i % pal.series.length], opacity: 0.85 },
        data: run.trades.flatMap((t, j) => (t.exit_reason === r ? [[t.margin_at_entry, t.pnl, j]] : [])),
        markLine:
          i === 0
            ? { symbol: 'none', silent: true, data: [{ yAxis: 0 }], lineStyle: { color: pal.faint, type: 'solid', width: 0.8 }, label: { show: false } }
            : undefined,
      })),
    }
    return { bp, req, scatter }
  }, [run, pal, phone, c.max_bp_util])

  return (
    <div className="flex flex-col gap-4">
      <Card>
        <CardHeader
          title="Buying power in use"
          sub={`Requirement / equity under ${MARGIN_LABEL[c.margin_model]}${c.margin_model === 'pm' ? ` (±${pct(c.pm_move, 0)})` : ''}, recomputed daily from closes`}
        />
        <div className="px-2 pb-3">
          <EChart option={bp} height={phone ? 200 : 260} />
        </div>
      </Card>
      <div className="grid gap-4 xl:grid-cols-2">
        <Card>
          <CardHeader title="Requirement vs equity" />
          <div className="px-2 pb-3">
            <EChart option={req} height={phone ? 200 : 260} />
          </div>
        </Card>
        <Card>
          <CardHeader title="P&L vs margin at entry" sub="One dot per trade, colored by exit reason" />
          <div className="px-2 pb-3">
            <EChart option={scatter} height={phone ? 240 : 260} />
          </div>
        </Card>
      </div>
    </div>
  )
}
