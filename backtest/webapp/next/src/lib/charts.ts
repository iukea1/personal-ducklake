import { C, axis, baseOption, type ChartOption } from '../components/EChart'
import { kmoney, money, pct, shortDate, spct } from './format'
import type { CompareRow, Run, Stretch } from './types'

type TipParam = { axisValue?: string; seriesName: string; value: unknown; marker: string }

/** ECharts HTML tooltips render their string as HTML: escape anything that comes from a run (labels, tickers). */
const ESC: Record<string, string> = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }
export const esc = (s: unknown) => String(s ?? '').replace(/[&<>"']/g, (c) => ESC[c])

function tipLines(ps: TipParam[], fmt: (v: number) => string) {
  const head = ps[0]?.axisValue ? `<div style="margin-bottom:4px;font-weight:600">${esc(shortDate(ps[0].axisValue))}</div>` : ''
  return head + ps.map((p) => `${p.marker}${esc(p.seriesName)}: <b>${typeof p.value === 'number' ? fmt(p.value) : '—'}</b>`).join('<br/>')
}

export function equityOption(run: Run, stretch: Stretch | null, bench: string, phone: boolean): ChartOption {
  const s = run.series
  const area =
    stretch && stretch.peak_date && stretch.trough_date
      ? {
          silent: true,
          itemStyle: { color: C.lossSoft },
          label: { show: !phone, position: 'insideTop', color: C.loss, fontSize: 11, formatter: 'Worst stretch' },
          data: [[{ xAxis: stretch.peak_date }, { xAxis: stretch.trough_date }]],
        }
      : undefined
  return {
    ...baseOption(phone),
    tooltip: { ...baseOption(phone).tooltip, formatter: (ps: TipParam[]) => tipLines(ps, (v) => money(v)) },
    xAxis: { type: 'category', data: s.date, boundaryGap: false, ...axis(phone), axisLabel: { color: C.muted, hideOverlap: true, formatter: (d: string) => shortDate(d) }, splitLine: { show: false } },
    yAxis: { type: 'value', scale: true, ...axis(phone), axisLabel: { color: C.muted, formatter: (v: number) => kmoney(v) } },
    series: [
      { name: 'This plan', type: 'line', data: s.equity, showSymbol: false, lineStyle: { width: 2.2, color: C.accent }, itemStyle: { color: C.accent }, markArea: area, markLine: optionsStartLine(run, phone) },
      { name: `${bench} buy-and-hold`, type: 'line', data: s.benchmark, showSymbol: false, lineStyle: { width: 1.6, color: C.spy }, itemStyle: { color: C.spy } },
    ],
  }
}

/** A portfolio that starts before its overlay can trade: a dashed line where the options begin. */
function optionsStartLine(run: Run, phone: boolean) {
  const cfg = run.config as { options?: { ticker?: string; structure?: string } | null }
  if (run.kind !== 'portfolio' || !cfg.options) return undefined
  const first = [...run.trades].map((t) => t.entry_date).sort()[0]
  const os = cfg.options.ticker === 'SPX' ? '2026-01-30' : '2024-02-01'
  const d = run.series.date.find((x) => x >= os)
  if (!d || d === run.series.date[0]) return undefined
  return {
    silent: true,
    symbol: 'none',
    lineStyle: { color: C.muted, type: 'dashed', width: 1 },
    label: { show: true, formatter: phone ? 'Options' : first ? 'Options data starts' : 'Options data starts (no trades)', color: C.muted, fontSize: 11, position: 'insideEndTop' },
    data: [{ xAxis: d }],
  }
}

export function drawdownOption(run: Run, bench: string, phone: boolean): ChartOption {
  const s = run.series
  return {
    ...baseOption(phone),
    tooltip: { ...baseOption(phone).tooltip, formatter: (ps: TipParam[]) => tipLines(ps, (v) => pct(v, 1)) },
    xAxis: { type: 'category', data: s.date, boundaryGap: false, ...axis(phone), axisLabel: { color: C.muted, hideOverlap: true, formatter: (d: string) => shortDate(d) }, splitLine: { show: false } },
    yAxis: { type: 'value', max: 0, ...axis(phone), axisLabel: { color: C.muted, formatter: (v: number) => pct(v, 0) } },
    series: [
      { name: 'This plan', type: 'line', data: s.drawdown, showSymbol: false, lineStyle: { width: 1.8, color: C.loss }, itemStyle: { color: C.loss }, areaStyle: { color: C.lossSoft } },
      { name: bench, type: 'line', data: s.bench_drawdown, showSymbol: false, lineStyle: { width: 1.4, color: C.spy }, itemStyle: { color: C.spy } },
    ],
  }
}

export function yearlyOption(run: Run, bench: string, phone: boolean): ChartOption {
  const y = run.yearly
  // with many years the value labels collide: the tooltip carries them instead
  const labels = !phone && y.length <= 6
  return {
    ...baseOption(phone),
    tooltip: { ...baseOption(phone).tooltip, axisPointer: { type: 'shadow' }, formatter: (ps: TipParam[]) => tipLines(ps.map((p) => ({ ...p, axisValue: undefined })), (v) => spct(v, 1)) },
    xAxis: { type: 'category', data: y.map((r) => String(r.year)), ...axis(phone), splitLine: { show: false } },
    yAxis: { type: 'value', ...axis(phone), axisLabel: { color: C.muted, formatter: (v: number) => pct(v, 0) } },
    series: [
      { name: 'This plan', type: 'bar', data: y.map((r) => r.ret), itemStyle: { color: C.accent, borderRadius: [3, 3, 0, 0] }, barMaxWidth: 34, label: { show: labels, position: 'top', color: C.ink, fontSize: 11, formatter: (p: { value: number }) => spct(p.value, 1) } },
      { name: bench, type: 'bar', data: y.map((r) => r.bench), itemStyle: { color: C.spy, borderRadius: [3, 3, 0, 0] }, barMaxWidth: 34, label: { show: labels, position: 'top', color: C.muted, fontSize: 11, formatter: (p: { value: number }) => spct(p.value, 1) } },
    ],
  }
}

export function histogramOption(run: Run, phone: boolean): ChartOption {
  const pnl = run.trades.map((t) => t.pnl).filter((x) => Number.isFinite(x))
  if (!pnl.length) return {}
  const lo = Math.min(...pnl, 0)
  const hi = Math.max(...pnl, 0)
  const n = Math.min(16, Math.max(6, Math.round(Math.sqrt(pnl.length) * 2)))
  const w = (hi - lo) / n || 1
  const bins = Array.from({ length: n }, (_, i) => ({ a: lo + i * w, b: lo + (i + 1) * w, n: 0 }))
  for (const p of pnl) bins[Math.min(n - 1, Math.floor((p - lo) / w))].n += 1
  return {
    ...baseOption(phone),
    legend: { show: false },
    tooltip: {
      ...baseOption(phone).tooltip,
      trigger: 'item',
      formatter: (p: { dataIndex: number }) => {
        const b = bins[p.dataIndex]
        return `${money(b.a)} to ${money(b.b)}<br/><b>${b.n}</b> trade${b.n === 1 ? '' : 's'}`
      },
    },
    grid: { ...baseOption(phone).grid, top: 12 },
    xAxis: { type: 'category', data: bins.map((b) => kmoney((b.a + b.b) / 2)), ...axis(phone), splitLine: { show: false }, name: 'P&L per trade', nameLocation: 'middle', nameGap: 28, nameTextStyle: { color: C.muted } },
    yAxis: { type: 'value', minInterval: 1, ...axis(phone) },
    series: [
      {
        type: 'bar',
        data: bins.map((b) => ({ value: b.n, itemStyle: { color: (b.a + b.b) / 2 >= 0 ? C.gain : C.loss, borderRadius: [3, 3, 0, 0] } })),
        barCategoryGap: '12%',
      },
    ],
  }
}

export function bpOption(run: Run, phone: boolean): ChartOption {
  const s = run.series
  return {
    ...baseOption(phone),
    tooltip: { ...baseOption(phone).tooltip, formatter: (ps: TipParam[]) => tipLines(ps, (v) => pct(v, 1)) },
    xAxis: { type: 'category', data: s.date, boundaryGap: false, ...axis(phone), axisLabel: { color: C.muted, hideOverlap: true, formatter: (d: string) => shortDate(d) }, splitLine: { show: false } },
    yAxis: { type: 'value', min: 0, ...axis(phone), axisLabel: { color: C.muted, formatter: (v: number) => pct(v, 0) } },
    series: [{ name: 'Buying power used', type: 'line', step: 'end', data: s.bp_util, showSymbol: false, lineStyle: { width: 1.6, color: C.accent }, itemStyle: { color: C.accent }, areaStyle: { color: C.accentSoft } }],
  }
}

/** Options P&L over time: the portfolio series when present, else closed-trade P&L cumulated on exit dates. */
export function optionsPnlOption(run: Run, phone: boolean): ChartOption {
  const s = run.series
  let data: (number | null)[]
  let name = 'Options P&L (realized + open, net of fees)'
  if (s.options_pnl_cum && s.options_pnl_cum.some((v) => v !== null)) data = s.options_pnl_cum
  else {
    name = 'Closed option trades, cumulative'
    const byDate = new Map<string, number>()
    for (const t of run.trades) byDate.set(t.exit_date, (byDate.get(t.exit_date) ?? 0) + t.pnl)
    let acc = 0
    data = s.date.map((d) => (acc += byDate.get(d) ?? 0))
  }
  return {
    ...baseOption(phone),
    tooltip: { ...baseOption(phone).tooltip, formatter: (ps: TipParam[]) => tipLines(ps, (v) => money(v)) },
    xAxis: { type: 'category', data: s.date, boundaryGap: false, ...axis(phone), axisLabel: { color: C.muted, hideOverlap: true, formatter: (d: string) => shortDate(d) }, splitLine: { show: false } },
    yAxis: { type: 'value', ...axis(phone), axisLabel: { color: C.muted, formatter: (v: number) => kmoney(v) } },
    series: [{ name, type: 'line', data, showSymbol: false, lineStyle: { width: 1.8, color: C.ink }, itemStyle: { color: C.ink } }],
  }
}

export function compareOption(rows: CompareRow[], bench: { symbol: string; total_return: number | null; max_drawdown: number | null }, phone: boolean): ChartOption {
  const pts = rows.filter((r) => r.total_return !== null && r.max_drawdown !== null)
  const others = pts.filter((r) => !r.this)
  const me = pts.filter((r) => r.this)
  const toPt = (r: CompareRow) => ({ value: [Math.abs(r.max_drawdown as number), r.total_return], name: r.label ?? r.id, id: r.id })
  return {
    ...baseOption(phone),
    tooltip: {
      ...baseOption(phone).tooltip,
      trigger: 'item',
      formatter: (p: { data: { value: number[]; name: string }; seriesName: string }) =>
        `<b>${esc(p.data.name)}</b><br/>Return ${spct(p.data.value[1], 1)}<br/>Worst drawdown −${pct(p.data.value[0], 1)}`,
    },
    xAxis: { type: 'value', name: 'Worst drawdown', nameLocation: 'middle', nameGap: 28, nameTextStyle: { color: C.muted }, scale: true, ...axis(phone), axisLabel: { color: C.muted, formatter: (v: number) => `−${pct(v, 1)}` } },
    yAxis: { type: 'value', name: 'Total return', nameTextStyle: { color: C.muted }, scale: true, ...axis(phone), axisLabel: { color: C.muted, formatter: (v: number) => pct(v, 1) } },
    series: [
      { name: 'Other variants', type: 'scatter', symbolSize: 10, data: others.map(toPt), itemStyle: { color: 'rgba(79,85,241,0.35)', borderColor: C.accent } },
      { name: 'This run', type: 'scatter', symbolSize: 16, data: me.map(toPt), itemStyle: { color: C.accent, borderColor: C.ink, borderWidth: 1.5 } },
      ...(bench.total_return !== null && bench.max_drawdown !== null
        ? [{ name: `${bench.symbol} buy-and-hold`, type: 'scatter', symbol: 'diamond', symbolSize: 16, data: [{ value: [Math.abs(bench.max_drawdown), bench.total_return], name: `${bench.symbol} buy-and-hold` }], itemStyle: { color: C.spy } }]
        : []),
    ],
  }
}
