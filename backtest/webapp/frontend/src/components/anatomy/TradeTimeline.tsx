import { useMemo, useState } from 'react'
import { graphic } from 'echarts/core'
import { int, longDate, money, num, pct, shortDate, signClass, smoney } from '../../lib/format'
import type { BaseRun, Trade } from '../../types'
import { EChart, useIsPhone, usePalette, type ChartOption } from '../EChart'
import { Card, CardHeader, cx, Icon } from '../ui'
import { TradeJournalLink } from '../journal/TradeJournalLink'
import { openTradeJournal } from '../journal/focus'
import type { TlItem, TradeTl } from './types'
import { DAY, esc, pack, timeAxis, ts, type RenderApi, type RenderParams } from './kit'

const ROW = 13
const MARK_TXT: Record<string, string> = { assigned: 'A', 'called away': 'C', 'put exercised': 'X', 'split roll': 'S', split: 'S' }

/** One lane per underlying; each position a bar from entry to exit (tracks inside a lane when they overlap). */
export function TradeTimeline({ run, tl }: { run: BaseRun; tl: TradeTl }) {
  const pal = usePalette()
  const phone = useIsPhone()
  const [sel, setSel] = useState<number | null>(null)
  const layout = useMemo(() => {
    const rows: string[] = []
    const laneOf: { lane: string; first: number; n: number }[] = []
    const rowOf = new Map<number, number>()
    for (const lane of tl.lanes) {
      const its = tl.items.filter((x) => (x.symbol || '?') === lane)
      const { track, tracks } = pack(its, (x) => ts(x.entry), (x) => ts(x.exit ?? x.entry) + DAY / 2)
      laneOf.push({ lane, first: rows.length, n: tracks })
      for (let k = 0; k < tracks; k++) rows.push(`${lane}\u0000${k}`)
      for (const it of its) rowOf.set(it.key, laneOf[laneOf.length - 1].first + (track.get(it) ?? 0))
    }
    return { rows, laneOf, rowOf }
  }, [tl])
  const byKey = useMemo(() => new Map(tl.items.map((x) => [x.key, x])), [tl])
  const option = useMemo<ChartOption>(() => {
    const { rows, laneOf, rowOf } = layout
    const bars = tl.items.map((x) => ({
      value: [ts(x.entry), ts(x.exit ?? x.entry), rowOf.get(x.key) ?? 0, x.pnl, x.key, x.open ? 1 : 0],
    }))
    const links = tl.links
      .map((l) => {
        const a = byKey.get(l.from)
        const b = byKey.get(l.to)
        if (!a || !b) return null
        return { value: [ts(a.exit ?? a.entry), rowOf.get(a.key) ?? 0, ts(b.entry), rowOf.get(b.key) ?? 0, a.key, b.key] }
      })
      .filter(Boolean)
    const marks = tl.items
      .filter((x) => x.mark)
      .map((x) => ({ value: [ts(x.exit ?? x.entry), rowOf.get(x.key) ?? 0], key: x.key, mark: x.mark as string }))
    const lanes = laneOf.map((l, i) => ({ value: [l.first, l.first + l.n - 1, i] }))
    const tip = (x: TlItem) => {
      const chain = x.chain !== null && x.chain !== undefined && (x.roll_n ?? 0) > 0 ? `<br/>roll ${x.roll_n} of #${x.chain}` : ''
      const pnlTxt = `<b style="color:${x.pnl >= 0 ? pal.pos : pal.neg}">${smoney(x.pnl)}</b> ${x.pnl >= 0 ? '(win)' : '(loss)'}`
      return `<b>#${x.id} ${esc(x.symbol)}</b>${x.qty ? ` · ${int(x.qty)}×` : ''} <span style="color:${pal.muted}">${esc(x.legs)}</span><br/>${shortDate(x.entry)} → ${x.exit ? shortDate(x.exit) : '…'}${x.open ? ' (still open)' : ''}<br/>${pnlTxt} · ${esc(x.exit_reason)}${chain}<br/><span style="color:${pal.accent}">click for the trade detail</span>`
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
      xAxis: { ...timeAxis(pal, tl.start, tl.end), position: 'top' },
      yAxis: {
        type: 'category',
        data: rows,
        inverse: true,
        axisLine: { show: false },
        axisTick: { show: false },
        splitLine: { show: false },
        axisLabel: {
          color: pal.muted,
          fontSize: phone ? 10 : 11,
          interval: 0,
          formatter: (v: string) => {
            const [lane, k] = v.split('\u0000')
            const l = laneOf.find((x) => x.lane === lane)
            return l && Number(k) === Math.floor((l.n - 1) / 2) ? lane : ''
          },
        },
      },
      dataZoom: [{ type: 'inside', xAxisIndex: 0, filterMode: 'weakFilter' }],
      series: [
        {
          // lane bands (alternating), so the lanes read as rows
          type: 'custom',
          silent: true,
          z: 0,
          data: lanes,
          renderItem: (params: RenderParams, api: RenderApi) => {
            const a = api.value(0)
            const b = api.value(1)
            const i = api.value(2)
            const h = api.size([0, 1])[1]
            const y0 = api.coord([0, a])[1] - h / 2
            const y1 = api.coord([0, b])[1] + h / 2
            const cs = params.coordSys
            return {
              type: 'rect',
              shape: { x: cs.x, y: y0, width: cs.width, height: y1 - y0 },
              style: { fill: i % 2 ? pal.grid : 'transparent' },
            }
          },
          encode: { x: -1, y: -1 },
          tooltip: { show: false },
        },
        {
          type: 'custom',
          z: 2,
          data: bars,
          cursor: 'pointer',
          encode: { x: [0, 1], y: 2 },
          renderItem: (params: RenderParams, api: RenderApi) => {
            const s = api.coord([api.value(0), api.value(2)])
            const e = api.coord([api.value(1), api.value(2)])
            const h = Math.min(Math.max(api.size([0, 1])[1] * 0.64, 4), 14)
            const pnl = api.value(3)
            const open = api.value(5) === 1
            const key = api.value(4)
            const cs = params.coordSys
            const rect = graphic.clipRectByRect(
              { x: s[0], y: s[1] - h / 2, width: Math.max(e[0] - s[0], 3), height: h },
              { x: cs.x, y: cs.y, width: cs.width, height: cs.height },
            )
            if (!rect) return null
            const color = pnl >= 0 ? pal.pos : pal.neg
            const selected = sel === key
            const children: Record<string, unknown>[] = [
              {
                type: 'rect',
                shape: { ...rect, r: 2 },
                style: {
                  fill: open ? 'transparent' : color,
                  opacity: open ? 1 : 0.85,
                  stroke: selected ? pal.text : open ? color : 'transparent',
                  lineWidth: selected ? 1.5 : 1,
                  lineDash: open ? [3, 2] : undefined,
                },
              },
            ]
            // the outcome as text too (not color only) where the bar is wide enough
            if (rect.width >= 11 && h >= 8)
              children.push({
                type: 'text',
                style: {
                  text: pnl >= 0 ? '+' : '−',
                  x: rect.x + rect.width - 2,
                  y: rect.y + rect.height / 2,
                  align: 'right',
                  verticalAlign: 'middle',
                  fill: open ? color : pal.panel,
                  font: `bold ${Math.min(h + 1, 11)}px sans-serif`,
                },
              })
            return { type: 'group', children }
          },
          tooltip: {
            formatter: (p: { data: { value: number[] } }) => {
              const x = byKey.get(p.data.value[4])
              return x ? tip(x) : ''
            },
          },
        },
        {
          // roll chains: old position's exit → the new position's entry
          type: 'custom',
          z: 3,
          data: links,
          encode: { x: [0, 2], y: [1, 3] },
          renderItem: (_params: RenderParams, api: RenderApi) => {
            const a = api.coord([api.value(0), api.value(1)])
            const b = api.coord([api.value(2), api.value(3)])
            const mx = Math.max(a[0], b[0]) + 4
            return {
              type: 'group',
              children: [
                {
                  type: 'polyline',
                  shape: { points: [a, [mx, a[1]], [mx, b[1]], b] },
                  style: { stroke: pal.accent, lineWidth: 1.2, fill: 'none' },
                },
                { type: 'circle', shape: { cx: b[0], cy: b[1], r: 2.2 }, style: { fill: pal.accent } },
              ],
            }
          },
          tooltip: {
            formatter: (p: { data: { value: number[] } }) => {
              const a = byKey.get(p.data.value[4])
              const b = byKey.get(p.data.value[5])
              return a && b ? `Roll: #${a.id} (${smoney(a.pnl)}) → #${b.id} (roll ${b.roll_n} of #${b.chain})` : ''
            },
          },
        },
        {
          type: 'scatter',
          z: 4,
          symbol: 'diamond',
          symbolSize: phone ? 13 : 16,
          data: marks.map((m) => ({ value: m.value, key: m.key, mark: m.mark })),
          itemStyle: { color: pal.warn, borderColor: pal.panel, borderWidth: 1 },
          label: {
            show: true,
            formatter: (p: { data: { mark: string } }) => MARK_TXT[p.data.mark] ?? '!',
            color: '#1a1205',
            fontSize: 9,
            fontWeight: 'bold',
          },
          tooltip: {
            formatter: (p: { data: { key: number; mark: string } }) => {
              const x = byKey.get(p.data.key)
              return x ? `<b>${esc(p.data.mark)}</b> · ${x.exit ? longDate(x.exit) : ''}<br/>${tip(x)}` : ''
            },
          },
        },
      ],
    }
  }, [layout, tl, byKey, pal, phone, sel])
  const height = Math.min(Math.max(layout.rows.length * ROW + 44, 96), 900)
  const t = sel !== null ? byKey.get(sel) ?? null : null
  const trade = t && !t.open ? run.trades[t.key] : null
  const wins = tl.items.filter((x) => !x.open && x.pnl > 0).length
  const losses = tl.items.filter((x) => !x.open && x.pnl <= 0).length
  const openN = tl.items.filter((x) => x.open).length
  const assigned = tl.items.filter((x) => x.mark).length
  return (
    <Card>
      <CardHeader
        title="Trade timeline"
        sub={`${tl.items.length.toLocaleString()} positions over ${tl.lanes.length} underlying${tl.lanes.length === 1 ? '' : 's'}; a bar runs entry → exit, overlapping positions stack inside the lane. Hover for the trade, click for its detail. Scroll to zoom.`}
      />
      <div className="flex flex-wrap gap-x-4 gap-y-1 px-4 pb-1 text-xs text-muted">
        <span className="inline-flex items-center gap-1.5">
          <span className="inline-flex h-2.5 w-5 items-center justify-end rounded-sm bg-pos pr-0.5 text-[9px] leading-none font-bold text-panel">+</span>
          win <b className="text-fg tabular-nums">{wins}</b>
        </span>
        <span className="inline-flex items-center gap-1.5">
          <span className="inline-flex h-2.5 w-5 items-center justify-end rounded-sm bg-neg pr-0.5 text-[9px] leading-none font-bold text-panel">−</span>
          loss <b className="text-fg tabular-nums">{losses}</b>
        </span>
        {openN > 0 && (
          <span className="inline-flex items-center gap-1.5">
            <span className="inline-block h-2.5 w-5 rounded-sm border border-dashed border-muted" />
            open at the end (marked) <b className="text-fg tabular-nums">{openN}</b>
          </span>
        )}
        {tl.links.length > 0 && (
          <span className="inline-flex items-center gap-1.5">
            <span className="inline-block h-0.5 w-5 bg-accent" />
            roll link <b className="text-fg tabular-nums">{tl.links.length}</b>
          </span>
        )}
        {assigned > 0 && (
          <span className="inline-flex items-center gap-1.5">
            <span className="inline-flex size-3 rotate-45 items-center justify-center bg-warn" />
            A assigned · C called away · S split <b className="text-fg tabular-nums">{assigned}</b>
          </span>
        )}
      </div>
      {tl.items.length === 0 ? (
        <div className="px-4 pb-4 text-sm text-muted">No option positions in this run.</div>
      ) : (
        <div className="px-2 pb-2">
          <EChart
            option={option}
            height={height}
            onClick={(p) => {
              const v = (p as unknown as { seriesIndex: number; data?: { value?: number[]; key?: number } })
              if (v.seriesIndex === 1 && v.data?.value) setSel(v.data.value[4] === sel ? null : v.data.value[4])
              else if (v.seriesIndex === 3 && v.data?.key !== undefined) setSel(v.data.key)
            }}
          />
        </div>
      )}
      {t && (
        <div className="fade-in border-t border-line px-4 py-3">
          <div className="mb-2 flex items-center justify-between gap-2">
            <div className="text-sm font-semibold text-fg">
              #{t.id} {t.symbol} · {shortDate(t.entry)} → {t.exit ? shortDate(t.exit) : '…'}{' '}
              <span className={cx('tabular-nums', signClass(t.pnl))}>{smoney(t.pnl)}</span>{' '}
              <span className="text-xs font-normal text-muted">{t.exit_reason}</span>
            </div>
            <button type="button" aria-label="Close trade detail" onClick={() => setSel(null)} className="rounded p-1 text-muted hover:text-fg">
              <Icon name="close" />
            </button>
          </div>
          {trade ? (
            <TradeDetail t={trade} run={run} />
          ) : (
            <div className="text-xs text-muted">
              Still open at the end: {t.legs}. P&L = its option cash flows (incl. fees) + the last marks.
              <button
                type="button"
                onClick={() =>
                  openTradeJournal((run as { kind?: string }).kind === 'portfolio' ? 'portfolio' : 'options', { runId: run.id, pid: t.id, date: t.entry })
                }
                className="ml-2 text-accent hover:underline"
              >
                Open #{t.id} in the journal
              </button>
            </div>
          )}
        </div>
      )}
    </Card>
  )
}

/** The trade's numbers (the Trades tab's detail fields) and the link into its journal rows. */
const DETAIL: [string, (t: Trade) => string][] = [
  ['Contracts', (t) => t.contracts],
  ['Qty', (t) => int(t.qty)],
  ['Expiration', (t) => shortDate(t.expiration)],
  ['Spot at entry', (t) => num(t.entry_S)],
  ['Spot at exit', (t) => num(t.exit_S)],
  ['Δ at entry', (t) => num(t.delta, 3)],
  ['IV at entry', (t) => pct(t.iv, 1)],
  ['Entry premium / sh', (t) => num(t.entry_premium)],
  ['Exit cost / sh', (t) => num(t.exit_cost)],
  ['Fees', (t) => money(t.fees, 2)],
  ['Margin at entry', (t) => money(t.margin_at_entry)],
  ['Return on margin', (t) => pct(t.return_on_margin, 2)],
  ['Days held', (t) => String(t.days_held)],
  ['Stale exit price', (t) => (t.stale_exit_price ? 'yes' : 'no')],
]

function TradeDetail({ t, run }: { t: Trade; run: BaseRun }) {
  return (
    <>
      <dl className="grid grid-cols-2 gap-x-6 gap-y-2 text-xs sm:grid-cols-3 lg:grid-cols-5">
        {DETAIL.map(([label, f]) => (
          <div key={label} className="min-w-0">
            <dt className="text-faint">{label}</dt>
            <dd className={cx('truncate text-fg tabular-nums', label === 'Contracts' && 'font-mono')} title={f(t)}>
              {f(t)}
            </dd>
          </div>
        ))}
      </dl>
      <TradeJournalLink run={run} t={t} />
    </>
  )
}
