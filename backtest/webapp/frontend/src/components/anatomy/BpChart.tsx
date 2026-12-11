import { useMemo, useState } from 'react'
import { kmoney, longDate, money, pct } from '../../lib/format'
import { axisStyle, baseOption, EChart, useIsPhone, usePalette, type ChartOption } from '../EChart'
import { Card, CardHeader, Segmented } from '../ui'
import type { Bp } from './types'
import { esc, symColor } from './kit'

const MAX_NAMES = 8
const MARK: Record<string, { label: string; symbol: string; tone: 'neg' | 'warn' | 'muted' }> = {
  'margin warning': { label: 'Margin warning', symbol: 'triangle', tone: 'warn' },
  'margin call': { label: 'Margin call', symbol: 'diamond', tone: 'neg' },
  liquidation: { label: 'Liquidation', symbol: 'rect', tone: 'neg' },
  'drawdown stop': { label: 'Drawdown stop', symbol: 'pin', tone: 'neg' },
  'drawdown resume': { label: 'Drawdown resume', symbol: 'circle', tone: 'muted' },
  'trailing stop': { label: 'Trailing stop', symbol: 'emptyCircle', tone: 'warn' },
}

/** Requirement (initial: BP used) stacked by underlying, BP available as headroom on top, equity as a line. */
export function BpChart({ bp }: { bp: Bp }) {
  const pal = usePalette()
  const phone = useIsPhone()
  const [mode, setMode] = useState<'name' | 'type'>(bp.per_underlying ? 'name' : 'type')
  const n = bp.dates.length
  const option = useMemo<ChartOption>(() => {
    const b = baseOption(pal, phone)
    type S = { name: string; data: number[]; color: string; split?: { o: number[]; s: number[] } }
    const stacks: S[] = []
    if (mode === 'name' && bp.by) {
      const names = Object.keys(bp.by)
      const top = names.slice(0, MAX_NAMES)
      top.forEach((k, i) => {
        const o = bp.by![k].options
        const s = bp.by![k].stock
        stacks.push({ name: k, data: o.map((v, t) => v + s[t]), color: symColor(pal, i), split: { o, s } })
      })
      if (names.length > MAX_NAMES) {
        const rest = names.slice(MAX_NAMES)
        const o = Array.from({ length: n }, (_, t) => rest.reduce((a, k) => a + bp.by![k].options[t], 0))
        const s = Array.from({ length: n }, (_, t) => rest.reduce((a, k) => a + bp.by![k].stock[t], 0))
        stacks.push({ name: `${rest.length} others`, data: o.map((v, t) => v + s[t]), color: pal.bench, split: { o, s } })
      }
      if (bp.unattributed) stacks.push({ name: 'Unattributed', data: bp.unattributed, color: pal.faint })
    } else {
      stacks.push({ name: 'Options requirement', data: bp.options, color: pal.series[0] })
      if (bp.stock.some((v) => v)) stacks.push({ name: 'Stock requirement', data: bp.stock, color: pal.series[2] })
    }
    const head = bp.bp_available.map((v) => Math.max(v, 0))
    const markers = bp.markers.filter((m) => MARK[m.type])
    const idx = new Map(bp.dates.map((d, i) => [d, i]))
    const types = [...new Set(markers.map((m) => m.type))]
    const markerSeries = types.map((ty) => {
      const ms = markers.filter((m) => m.type === ty)
      const tone = MARK[ty].tone
      const color = tone === 'neg' ? pal.neg : tone === 'warn' ? pal.warn : pal.muted
      return {
        name: MARK[ty].label,
        type: 'scatter',
        symbol: MARK[ty].symbol,
        symbolSize: phone ? 9 : 11,
        z: 5,
        itemStyle: { color, borderColor: pal.panel, borderWidth: 1 },
        data: ms.map((m) => {
          const i = idx.get(m.date) ?? 0
          return { value: [m.date, bp.bp_used[i] + Math.max(bp.bp_available[i], 0)], detail: m.detail, type: ty }
        }),
        tooltip: {
          trigger: 'item',
          formatter: (p: { data: { value: [string, number]; detail: string | null; type: string } }) =>
            `<b>${esc(MARK[p.data.type].label)}</b> · ${longDate(p.data.value[0])}<div style="max-width:340px;white-space:normal;color:${pal.muted}">${esc(p.data.detail)}</div>`,
        },
      }
    })
    const names = [...stacks.map((s) => s.name), 'BP available', 'Equity', ...types.map((t) => MARK[t].label)]
    return {
      ...b,
      grid: { ...b.grid, top: phone ? 8 + 18 * Math.ceil(names.length / 3) : 40 },
      legend: { ...b.legend, type: 'scroll', left: 0, right: 0, data: names },
      tooltip: {
        ...b.tooltip,
        formatter: (ps: { dataIndex: number; seriesType: string }[]) => {
          const p = ps.find((x) => x.seriesType === 'line')
          if (!p) return ''
          const i = p.dataIndex
          const used = bp.bp_used[i]
          const eq = bp.equity[i]
          const lines = stacks
            .filter((s) => s.data[i])
            .map((s) => {
              const sp = s.split && s.split.o[i] && s.split.s[i] ? ` <span style="color:${pal.faint}">(opt ${kmoney(s.split.o[i])} · stk ${kmoney(s.split.s[i])})</span>` : s.split && s.split.s[i] ? ` <span style="color:${pal.faint}">(stock)</span>` : ''
              return `<span style="display:inline-block;width:8px;height:8px;border-radius:2px;background:${s.color};margin-right:6px"></span>${esc(s.name)} <b>${money(s.data[i])}</b>${sp}`
            })
          const util = eq > 0 ? used / eq : null
          return `<b>${longDate(bp.dates[i])}</b><br/>${lines.join('<br/>')}${lines.length ? '<br/>' : ''}<span style="color:${pal.muted}">Requirement</span> <b>${money(used)}</b>${util !== null ? ` (${pct(util, 0)} of equity)` : ''}<br/><span style="color:${pal.muted}">BP available</span> <b style="color:${bp.bp_available[i] < 0 ? pal.neg : pal.text}">${money(bp.bp_available[i])}</b><br/><span style="color:${pal.muted}">Equity</span> <b>${money(eq)}</b>${bp.cover_credit && bp.cover_credit[i] ? `<br/><span style="color:${pal.faint}">+ cover credit ${money(bp.cover_credit[i])}</span>` : ''}`
        },
      },
      xAxis: {
        type: 'category',
        data: bp.dates,
        boundaryGap: false,
        ...axisStyle(pal),
        splitLine: { show: false },
        axisLabel: { color: pal.faint, hideOverlap: true, formatter: (v: string) => v.slice(0, 7) },
      },
      yAxis: { type: 'value', ...axisStyle(pal, phone), axisLabel: { color: pal.faint, formatter: kmoney } },
      dataZoom: [{ type: 'inside' }],
      series: [
        ...stacks.map((s) => ({
          name: s.name,
          type: 'line',
          stack: 'bp',
          data: s.data,
          showSymbol: false,
          lineStyle: { width: 0.6, color: s.color },
          itemStyle: { color: s.color },
          areaStyle: { color: s.color, opacity: 0.7 },
          emphasis: { focus: 'series' },
        })),
        {
          name: 'BP available',
          type: 'line',
          stack: 'bp',
          data: head,
          showSymbol: false,
          lineStyle: { width: 0.6, color: pal.pos, type: 'dashed' },
          itemStyle: { color: pal.pos },
          areaStyle: { color: pal.pos, opacity: 0.1 },
        },
        {
          name: 'Equity',
          type: 'line',
          data: bp.equity,
          showSymbol: false,
          lineStyle: { width: 1.6, color: pal.text },
          itemStyle: { color: pal.text },
          z: 4,
        },
        ...markerSeries,
      ],
    }
  }, [bp, mode, pal, phone, n])
  const counts = bp.markers.reduce<Record<string, number>>((a, m) => ((a[m.type] = (a[m.type] ?? 0) + 1), a), {})
  return (
    <Card>
      <CardHeader
        title="Buying power by underlying"
        sub={
          <>
            Initial requirement (BP used) stacked{' '}
            {mode === 'name' ? 'by underlying (options + stock)' : 'by type'}; the dashed band on top is BP available (equity + cover
            credit − requirement), the line is equity.
            {!bp.per_underlying && ' This run was saved before the per-underlying split: run it again to get it.'}
            {bp.unattributed_max !== undefined && bp.unattributed_max > 0.01 && ` Unattributed up to ${money(bp.unattributed_max, 2)}.`}
          </>
        }
        right={
          bp.per_underlying ? (
            <div className="w-64">
              <Segmented
                label="Stack by"
                size="sm"
                value={mode}
                onChange={setMode}
                options={[
                  { value: 'name', label: 'By underlying' },
                  { value: 'type', label: 'Options vs stock' },
                ]}
              />
            </div>
          ) : null
        }
      />
      <div className="px-2 pb-2">
        <EChart option={option} height={phone ? 300 : 360} />
      </div>
      {Object.keys(counts).length > 0 && (
        <div className="flex flex-wrap gap-x-4 gap-y-1 border-t border-line px-4 py-2 text-xs text-muted">
          {Object.entries(counts).map(([k, v]) => (
            <span key={k}>
              {MARK[k]?.label ?? k} <b className="text-fg tabular-nums">{v}</b>
            </span>
          ))}
        </div>
      )}
    </Card>
  )
}
