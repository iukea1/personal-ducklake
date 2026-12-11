import { useMemo } from 'react'
import { graphic } from 'echarts/core'
import { kmoney, longDate, pct, shortDate } from '../../lib/format'
import { EChart, useIsPhone, usePalette, type ChartOption } from '../EChart'
import { Card, CardHeader } from '../ui'
import type { UniTl } from './types'
import { esc, symColor, timeAxis, ts, type RenderApi, type RenderParams } from './kit'

/** Universe membership: one lane per symbol, a segment per reconstitution period it was a member of; adds, drops,
 *  delistings and reused-ticker segment cuts marked. */
export function UniverseTimeline({ u, end }: { u: UniTl; end: string | null }) {
  const pal = usePalette()
  const phone = useIsPhone()
  const option = useMemo<ChartOption>(() => {
    const syms = u.symbols
    const lane = new Map(syms.map((s, i) => [s, i]))
    const segs: { value: number[]; sym: string; p: number }[] = []
    u.periods.forEach((p, k) => {
      for (const s of p.members) {
        segs.push({ value: [ts(p.start), ts(p.end ?? end ?? p.start), lane.get(s) ?? 0, k], sym: s, p: k })
      }
    })
    const adds: { value: [string, number]; sym: string; p: number }[] = []
    const drops: { value: [string, number]; sym: string; p: number }[] = []
    u.periods.forEach((p, k) => {
      if (k > 0) for (const s of p.adds) adds.push({ value: [p.start, lane.get(s) ?? 0], sym: s, p: k })
      for (const s of p.drops) drops.push({ value: [p.start, lane.get(s) ?? 0], sym: s, p: k })
    })
    const cuts = u.cuts.filter((c) => lane.has(c.symbol)).map((c) => ({ value: [c.date, lane.get(c.symbol) ?? 0], c }))
    const dels = u.delistings
      .filter((d) => lane.has(d.symbol) && !u.cuts.some((c) => c.symbol === d.symbol && c.date === d.date))
      .map((d) => ({ value: [d.date, lane.get(d.symbol) ?? 0], d }))
    const segTip = (sym: string, k: number) => {
      const p = u.periods[k]
      const w = p.weights[sym]
      return `<b>${esc(sym)}</b> · member ${shortDate(p.start)} → ${p.end ? shortDate(p.end) : '…'}${w !== undefined ? ` · weight ${pct(w, 1)}` : ''}<br/><span style="color:${pal.muted}">period ${k + 1} of ${u.periods.length} (signal ${shortDate(p.signal_date)}): ${esc(p.members.join(', '))}</span>${p.adds.length && k > 0 ? `<br/>added: ${esc(p.adds.join(', '))}` : ''}${p.drops.length ? `<br/>dropped: ${esc(p.drops.join(', '))}` : ''}`
    }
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
      },
      xAxis: { ...timeAxis(pal, u.periods[0]?.start, end), position: 'top' },
      yAxis: {
        type: 'category',
        data: syms,
        inverse: true,
        axisLine: { show: false },
        axisTick: { show: false },
        splitArea: { show: true, areaStyle: { color: ['transparent', pal.grid] } },
        axisLabel: { color: pal.muted, fontSize: phone ? 10 : 11, interval: 0 },
      },
      dataZoom: [{ type: 'inside', xAxisIndex: 0, filterMode: 'weakFilter' }],
      series: [
        {
          type: 'custom',
          z: 2,
          data: segs,
          encode: { x: [0, 1], y: 2 },
          renderItem: (params: RenderParams, api: RenderApi) => {
            const s = api.coord([api.value(0), api.value(2)])
            const e = api.coord([api.value(1), api.value(2)])
            const h = Math.max(api.size([0, 1])[1] * 0.5, 4)
            const cs = params.coordSys
            const rect = graphic.clipRectByRect(
              { x: s[0] + 1, y: s[1] - h / 2, width: Math.max(e[0] - s[0] - 2, 2), height: h },
              { x: cs.x, y: cs.y, width: cs.width, height: cs.height },
            )
            if (!rect) return null
            return { type: 'rect', shape: { ...rect, r: 2 }, style: { fill: symColor(pal, api.value(2) % 11), opacity: 0.8 } }
          },
          tooltip: { formatter: (p: { data: { sym: string; p: number } }) => segTip(p.data.sym, p.data.p) },
        },
        {
          name: 'Added',
          type: 'scatter',
          z: 3,
          symbol: 'triangle',
          symbolSize: 10,
          itemStyle: { color: pal.pos, borderColor: pal.panel, borderWidth: 1 },
          data: adds,
          tooltip: { formatter: (p: { data: { sym: string; p: number } }) => `<b>Added</b> · ${esc(p.data.sym)} · ${longDate(u.periods[p.data.p].start)}` },
        },
        {
          name: 'Dropped',
          type: 'scatter',
          z: 3,
          symbol: 'triangle',
          symbolRotate: 180,
          symbolSize: 10,
          itemStyle: { color: pal.neg, borderColor: pal.panel, borderWidth: 1 },
          data: drops,
          tooltip: { formatter: (p: { data: { sym: string; p: number } }) => `<b>Dropped</b> · ${esc(p.data.sym)} · ${longDate(u.periods[p.data.p].start)}` },
        },
        {
          name: 'Reused-ticker cut',
          type: 'scatter',
          z: 4,
          symbol: 'rect',
          symbolSize: [4, 18],
          itemStyle: { color: pal.warn },
          label: { show: true, position: 'right', formatter: 'cut', color: pal.warn, fontSize: 10 },
          data: cuts,
          tooltip: {
            formatter: (p: { data: { c: UniTl['cuts'][number] } }) => {
              const c = p.data.c
              return `<b>Reused ticker: segment cut</b> · ${esc(c.symbol)}<br/>its ${c.segment_end ? shortDate(c.segment_end) : ''} segment ended (another company uses the ticker after), sold ${longDate(c.date)}${c.later_periods ? `<br/>not bought again for the later issuer (${c.later_periods} period${c.later_periods === 1 ? '' : 's'})` : ''}`
            },
          },
        },
        {
          name: 'Delisted',
          type: 'scatter',
          z: 4,
          symbol: 'path://M0,0 L10,10 M10,0 L0,10',
          symbolSize: 9,
          itemStyle: { color: pal.neg, borderColor: pal.neg, borderWidth: 2 },
          data: dels,
          tooltip: {
            formatter: (p: { data: { d: UniTl['delistings'][number] } }) =>
              `<b>Delisted</b> · ${esc(p.data.d.symbol)} · ${longDate(p.data.d.date)}<br/>${esc(p.data.d.reason)} (${kmoney(p.data.d.value)})`,
          },
        },
      ],
    }
  }, [u, end, pal, phone])
  return (
    <Card>
      <CardHeader
        title="Universe membership"
        sub={`${u.label ?? 'Universe'}: ${u.periods.length} reconstitution${u.periods.length === 1 ? '' : 's'}, ${u.symbols.length} names, ${u.turnover_names ?? 0} added after the start. Green ▲ added, red ▼ dropped, amber bar a reused-ticker segment cut, red × a delisting.`}
      />
      <div className="px-2 pb-2">
        <EChart option={option} height={Math.max(u.symbols.length * 26 + 44, 140)} />
      </div>
      {u.cuts.length > 0 && (
        <ul className="border-t border-line px-4 py-2 text-xs text-muted">
          {u.cuts.map((c) => (
            <li key={`${c.symbol}-${c.date}`}>
              <b className="text-warn">{c.symbol}</b>: reused ticker, its segment ended {c.segment_end ?? c.date}; sold {c.date}
              {c.later_periods ? `, not bought again for the later issuer (${c.later_periods} period${c.later_periods === 1 ? '' : 's'})` : ''}
            </li>
          ))}
        </ul>
      )}
    </Card>
  )
}
