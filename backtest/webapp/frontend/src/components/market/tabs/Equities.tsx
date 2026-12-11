/* Market tab "Equities" (#/market/equities, GET /api/market/equities, optlab/market_equities.py): index performance
   and trend chart, index scorecard, sector/style/cross-asset ETF returns, relative-strength ratios, a sector rotation
   map (RRG style) and S&P 500 seasonality.
   New panels for this tab go in this file (and their data in optlab/market_equities.py); see kit.tsx for the
   building blocks. */
import { useMemo, useState } from 'react'
import { num, pct, shortDate, signClass, spct } from '../../../lib/format'
import type { MarketHistory, MarketReturns } from '../../../types'
import { esc } from '../../anatomy/kit'
import { axisStyle, EChart, useIsPhone, usePalette } from '../../EChart'
import { cx, Segmented } from '../../ui'
import {
  AboutNote, bwArea, type BwEpisode, catAxis, chartBase, firstIndex, heatBg, line, MiniStat, pairs, Panel, RangeSel, rangeStart,
  SectionTitle, SortTable, Spark, type TabMeta, TabBody, timeAxes, useMarketTab, useRange,
} from '../kit'

export interface EquitiesData extends TabMeta {
  history: Pick<MarketHistory, 'date' | 'spx' | 'ndx' | 'rut' | 'spx_sma50' | 'spx_sma200' | 'spx_dd52'>
  backwardation: BwEpisode[]
  indexes: MarketReturns[]
  etfs: MarketReturns[]
  rs: {
    pairs: RsPair[]
    series: Record<string, (number | null)[]> & { date: string[] }
    takeaway: string | null
  }
  rrg: {
    sectors: RrgSector[]
    quadrants: Record<Quadrant, string[]>
    takeaway: string | null
    as_of: string | null
    params: { tail: number; trend: number; norm: number; mom_lag: number }
  }
  season: {
    months: SeasonMonth[]
    current: SeasonCurrent | null
    holidays: HolidayRow[]
    next_holiday: { holiday: string; date: string | null; all_mean: number; all_up: number; all_n: number } | null
    dow: { dow: number; n: number; mean: number; median: number; up: number; sd: number }[]
    takeaway: string | null
  }
}

interface RsPair {
  id: string
  num: string
  den: string
  label: string
  rising: string
  date: string
  ratio: number | null
  chg_1m: number | null
  chg_3m: number | null
  vs_sma50: number | null
}
type Quadrant = 'Leading' | 'Weakening' | 'Lagging' | 'Improving'
interface RrgSector {
  symbol: string
  name: string
  dates: string[]
  ratio: number[]
  mom: number[]
  quadrant: Quadrant
  rs_chg_tail: number | null
}
interface SeasonMonth {
  m: number
  n: number
  mean: number
  median: number
  up: number
  best: number
  best_y: number
  worst: number
  worst_y: number
}
interface SeasonCurrent {
  cur_m: number
  cur_k: number
  cur_mtd: number | null
  hist_mtd_median: number | null
  hist_mtd_mean: number | null
  hist_mtd_up: number | null
  hist_mtd_n: number
  y0: number
  last_full_month: string
  month_mean?: number
  month_median?: number
  month_up?: number
  month_n?: number
}
interface HolidayRow {
  holiday: string
  n: number
  first: string
  last: string
  before_mean: number
  before_median: number
  before_up: number
  after_mean: number
  after_median: number
  after_up: number
}

export default function Equities() {
  const q = useMarketTab<EquitiesData>('equities')
  return (
    <TabBody q={q} skeleton={3}>
      {(m) => (
        <>
          <EquitySection m={m} />
          <RelativeStrength m={m} />
          <RotationMap m={m} />
          <Seasonality m={m} />
          <AboutNote>
            <p>
              Index levels are price returns from lake.silver.index_prices; ETFs are total returns with dividends reinvested
              (lake.prices_adjusted.close_tr). Horizons are sessions: 1W/1M/3M/1Y = 5/21/63/252; YTD is vs the prior year's last
              close. Lake snapshot {m.snapshot}, built in {m.seconds.toFixed(1)} s, cached 15 minutes.
            </p>
          </AboutNote>
        </>
      )}
    </TabBody>
  )
}

/* ------------------------------------------------------------------------------------- equity complex */

const RET_COLS: { k: keyof MarketReturns; label: string; scale: number }[] = [
  { k: 'r1d', label: '1D', scale: 0.02 },
  { k: 'r1w', label: '1W', scale: 0.04 },
  { k: 'r1m', label: '1M', scale: 0.08 },
  { k: 'r3m', label: '3M', scale: 0.12 },
  { k: 'ytd', label: 'YTD', scale: 0.25 },
  { k: 'r1y', label: '1Y', scale: 0.3 },
]

function EquitySection({ m }: { m: EquitiesData }) {
  return (
    <>
      <SectionTitle
        id="mk-equity"
        title="Equity complex"
        sub="Index levels are price returns (lake.silver.index_prices); ETFs are total returns with dividends reinvested (prices_adjusted.close_tr). 1W/1M/3M/1Y = 5/21/63/252 sessions."
      />
      <div className="grid gap-4 lg:grid-cols-5">
        <IndexChart m={m} />
        <IndexCard m={m} />
      </div>
      <SectorHeat m={m} />
    </>
  )
}

function IndexChart({ m }: { m: EquitiesData }) {
  const p = usePalette()
  const phone = useIsPhone()
  const [range, setRange] = useRange('1Y')
  const [view, setView] = useState<'rel' | 'spx'>('rel')
  const option = useMemo(() => {
    const h = m.history
    const start = rangeStart(m.as_of, range)
    const i0 = firstIndex(h.date, start)
    if (view === 'rel') {
      const rebased = (vals: (number | null)[]) => {
        let base: number | null = null
        for (let i = i0; i < vals.length && base === null; i++) base = vals[i]
        return pairs(h.date, vals.map((v) => (v === null || base === null ? null : v / base - 1)), i0)
      }
      const fmt = (v: number) => spct(v, 1)
      return {
        ...chartBase(p, phone, fmt),
        ...timeAxes(p, phone, (v) => spct(v, 0)),
        series: [
          line('S&P 500', rebased(h.spx), p.series[0], { markArea: bwArea(m, start, p), markLine: { silent: true, symbol: 'none', data: [{ yAxis: 0 }], lineStyle: { color: p.border, type: 'solid' }, label: { show: false } } }),
          line('Nasdaq-100', rebased(h.ndx), p.series[1]),
          line('Russell 2000', rebased(h.rut), p.series[2]),
        ],
      }
    }
    const fmt = (v: number) => num(v, 0)
    return {
      ...chartBase(p, phone, fmt),
      ...timeAxes(p, phone, (v) => num(v, 0)),
      series: [
        line('S&P 500', pairs(h.date, h.spx, i0), p.series[0], { markArea: bwArea(m, start, p), lineStyle: { width: 1.8, color: p.series[0] } }),
        line('50-day avg', pairs(h.date, h.spx_sma50, i0), p.series[1], { lineStyle: { width: 1.2, color: p.series[1], type: [4, 3] } }),
        line('200-day avg', pairs(h.date, h.spx_sma200, i0), p.series[2], { lineStyle: { width: 1.2, color: p.series[2], type: [4, 3] } }),
      ],
    }
  }, [m, p, phone, range, view])

  return (
    <Panel
      className="lg:col-span-3"
      pid="equities_index_chart"
      title={view === 'rel' ? 'Index performance' : 'S&P 500 trend'}
      sub={
        <>
          {view === 'rel' ? 'Change since the start of the range' : 'Level with its 50- and 200-day averages'}
          <span className="text-neg/80"> · shaded: VIX term structure in backwardation</span>
        </>
      }
      right={
        <div className="flex flex-wrap items-center gap-2">
          <div className="w-44">
            <Segmented
              label="Chart view"
              size="sm"
              value={view}
              onChange={setView}
              options={[
                { value: 'rel', label: 'Relative' },
                { value: 'spx', label: 'S&P trend' },
              ]}
            />
          </div>
          <RangeSel value={range} onChange={setRange} />
        </div>
      }
    >
      <div className="px-2 pb-3">
        <EChart option={option} height={phone ? 260 : 330} />
      </div>
    </Panel>
  )
}

function IndexCard({ m }: { m: EquitiesData }) {
  const rows: { label: string; k: keyof MarketReturns; fmt: (v: number | null) => string; signed?: boolean; hint?: string }[] = [
    { label: 'Last', k: 'last', fmt: (v) => num(v, 0) },
    ...RET_COLS.map((c) => ({ label: c.label, k: c.k, fmt: (v: number | null) => spct(v, 1), signed: true })),
    { label: 'vs 50-day', k: 'vs_sma50', fmt: (v) => spct(v, 1), signed: true, hint: 'distance from the 50-session average' },
    { label: 'vs 200-day', k: 'vs_sma200', fmt: (v) => spct(v, 1), signed: true, hint: 'distance from the 200-session average' },
    { label: 'From 52W high', k: 'dd_52w', fmt: (v) => spct(v, 1), signed: true, hint: 'drawdown from the 252-session closing high' },
    { label: '20D realized vol', k: 'rv20', fmt: (v) => pct(v, 1), hint: 'annualized, close-to-close' },
  ]
  return (
    <Panel className="lg:col-span-2" pid="equities_scorecard" title="Index scorecard" sub={`Closes as of ${shortDate(m.indexes[0]?.date)}`}>
      <div className="px-4 pb-4">
        <table className="w-full text-[13px]">
          <thead>
            <tr className="border-b border-line text-xs text-faint">
              <th className="py-1.5 text-left font-medium" />
              {m.indexes.map((r) => (
                <th key={r.symbol} className="py-1.5 text-right font-medium">
                  <div className="text-fg">{r.symbol}</div>
                  <div className="hidden text-[11px] font-normal sm:block">{r.name}</div>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.label} className="border-b border-line/60 last:border-0">
                <td className="py-1.5 pr-2 text-muted" title={row.hint}>
                  {row.label}
                </td>
                {m.indexes.map((r) => {
                  const v = r[row.k] as number | null
                  return (
                    <td key={r.symbol} className={cx('py-1.5 text-right tabular-nums', row.signed ? signClass(v) : 'text-fg')}>
                      {row.fmt(v)}
                    </td>
                  )
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Panel>
  )
}

type SortKey = 'order' | (typeof RET_COLS)[number]['k']

function SectorHeat({ m }: { m: EquitiesData }) {
  const [sort, setSort] = useState<SortKey>('order')
  const groups: { g: string; label: string }[] = [
    { g: 'style', label: 'Benchmarks & style' },
    { g: 'sector', label: 'S&P sectors (SPDR)' },
    { g: 'cross', label: 'Cross-asset' },
  ]
  const sorted = (rows: MarketReturns[]) =>
    sort === 'order' ? rows : [...rows].sort((a, b) => ((b[sort] as number | null) ?? -9) - ((a[sort] as number | null) ?? -9))
  return (
    <Panel
      pid="equities_etfs"
      title="Sector & style returns"
      sub="Total return per ETF; color intensity scales per column. Click a column to sort sectors."
      right={
        sort !== 'order' ? (
          <button type="button" className="min-h-9 text-xs text-accent hover:underline sm:min-h-7" onClick={() => setSort('order')}>
            Reset order
          </button>
        ) : undefined
      }
    >
      <div className="overflow-x-auto px-2 pb-3 sm:px-4">
        <table className="w-full min-w-[640px] border-separate border-spacing-0 text-[13px]">
          <thead>
            <tr className="text-xs text-faint">
              <th className="sticky left-0 z-10 bg-panel py-1.5 pr-2 text-left font-medium">ETF</th>
              {RET_COLS.map((c) => (
                <th key={c.k} className="px-0.5 py-1.5 text-right font-medium">
                  <button
                    type="button"
                    onClick={() => setSort(c.k)}
                    className={cx('min-h-7 w-full rounded px-1.5 text-right hover:text-fg', sort === c.k && 'text-fg underline underline-offset-4')}
                  >
                    {c.label}
                  </button>
                </th>
              ))}
              <th className="px-2 py-1.5 text-right font-medium">vs 200d</th>
              <th className="px-2 py-1.5 text-right font-medium">52W high</th>
              <th className="px-2 py-1.5 text-right font-medium">RV 20d</th>
              <th className="hidden w-24 py-1.5 pl-2 text-left font-medium md:table-cell">3M</th>
            </tr>
          </thead>
          {groups.map(({ g, label }) => {
            const rows = sorted(m.etfs.filter((r) => r.grp === g))
            return (
              <tbody key={g}>
                <tr>
                  <td colSpan={11} className="sticky left-0 bg-panel pt-3 pb-1 text-[11px] font-medium tracking-wide text-faint uppercase">
                    {label}
                  </td>
                </tr>
                {rows.map((r) => (
                  <tr key={r.symbol} className="group">
                    <td className="sticky left-0 z-10 border-b border-line/60 bg-panel py-1.5 pr-2">
                      <span className="font-semibold text-fg">{r.symbol}</span>
                      <span className="ml-1.5 hidden text-xs text-faint sm:inline">{r.name}</span>
                    </td>
                    {RET_COLS.map((c) => {
                      const v = r[c.k] as number | null
                      return (
                        <td
                          key={c.k}
                          className="border-b border-line/60 px-2 py-1.5 text-right text-fg tabular-nums"
                          style={{ background: heatBg(v, c.scale) }}
                          title={`${r.symbol} ${c.label}: ${spct(v, 2)}`}
                        >
                          {spct(v, 1)}
                        </td>
                      )
                    })}
                    <td className={cx('border-b border-line/60 px-2 py-1.5 text-right tabular-nums', signClass(r.vs_sma200))}>
                      {spct(r.vs_sma200, 1)}
                    </td>
                    <td className="border-b border-line/60 px-2 py-1.5 text-right text-muted tabular-nums">{spct(r.dd_52w, 1)}</td>
                    <td className="border-b border-line/60 px-2 py-1.5 text-right text-muted tabular-nums">{pct(r.rv20, 0)}</td>
                    <td className="hidden border-b border-line/60 py-1 pl-2 md:table-cell">
                      <Spark values={r.spark} className="h-5 w-24" color={(r.r3m ?? 0) >= 0 ? 'var(--pos)' : 'var(--neg)'} />
                    </td>
                  </tr>
                ))}
              </tbody>
            )
          })}
        </table>
      </div>
    </Panel>
  )
}

/* ------------------------------------------------------------------------------------- relative strength */

function RelativeStrength({ m }: { m: EquitiesData }) {
  const p = usePalette()
  const phone = useIsPhone()
  const [range, setRange] = useRange('1Y')
  const [hidden, setHidden] = useState<Record<string, boolean>>({ hyg_ief: true, smh_spy: true, cper_gld: true, iwf_iwd: true })
  const rs = m.rs
  const option = useMemo(() => {
    const s = rs.series
    const i0 = firstIndex(s.date, rangeStart(m.as_of, range))
    const fmt = (v: number) => spct(v, 1)
    const shown = rs.pairs.filter((x) => !hidden[x.id])
    return {
      ...chartBase(p, phone, fmt),
      legend: { show: false },
      ...timeAxes(p, phone, (v) => spct(v, 0)),
      series: shown.map((x) => {
        const vals = s[x.id] ?? []
        let base: number | null = null
        for (let i = i0; i < vals.length && base === null; i++) base = vals[i]
        const color = p.series[rs.pairs.indexOf(x) % p.series.length]
        return line(`${x.num}/${x.den}`, pairs(s.date, vals.map((v) => (v === null || base === null ? null : v / base - 1)), i0), color, {
          lineStyle: { width: 1.6, color, type: rs.pairs.indexOf(x) >= p.series.length ? [4, 3] : 'solid' },
          markLine: { silent: true, symbol: 'none', data: [{ yAxis: 0 }], lineStyle: { color: p.border, type: 'solid' }, label: { show: false } },
        })
      }),
    }
  }, [rs, m.as_of, p, phone, range, hidden])
  return (
    <>
      <SectionTitle
        id="mk-rs"
        title="Relative strength"
        sub="Total-return ratios (prices_adjusted.close_tr). Rising = the first ETF beats the second; for most pairs that is risk-on."
      />
      <Panel
        pid="equities_rs"
        title="Ratio lines, rebased to the start of the range"
        sub={rs.takeaway ?? undefined}
        right={<RangeSel value={range} onChange={setRange} />}
        about={
          <>
            Each line is close_tr(A) / close_tr(B), dividends reinvested on both sides, divided by its value on the first day of the
            range. Rising = A outperforms B. Tiles: change in the ratio over 21 and 63 sessions, and the ratio vs its own 50-session
            average (above = uptrend). Risk-appetite ratios in the takeaway: IWM/SPY, XLY/XLP, HYG/IEF, SMH/SPY, CPER/GLD (RSP/SPY,
            QQQ/SPY and IWF/IWD describe leadership, not risk). CPER (copper futures fund) and GLD carry no dividends. Daily for the
            last 2 years, weekly before that. ETF history starts 2016.
          </>
        }
      >
        <div className="grid grid-cols-2 gap-2 px-4 pb-3 sm:grid-cols-4">
          {rs.pairs.map((x, i) => {
            const off = !!hidden[x.id]
            const up = (x.vs_sma50 ?? 0) > 0
            return (
              <button
                key={x.id}
                type="button"
                aria-pressed={!off}
                onClick={() => setHidden((h) => ({ ...h, [x.id]: !h[x.id] }))}
                title={`Rising = ${x.rising}. Click to ${off ? 'show' : 'hide'} on the chart.`}
                className={cx('min-w-0 rounded-lg border px-2.5 py-2 text-left transition-colors', off ? 'border-line bg-panel opacity-60' : 'border-line-strong bg-panel-2')}
              >
                <div className="flex items-center gap-1.5 truncate text-[11px] font-medium tracking-wide text-faint uppercase">
                  <span className="inline-block size-2 shrink-0 rounded-full" style={{ background: p.series[i % p.series.length] }} aria-hidden="true" />
                  {x.num}/{x.den}
                </div>
                <div className="truncate text-xs text-muted">{x.label}</div>
                <div className="mt-1 flex flex-wrap gap-x-2 text-xs whitespace-nowrap tabular-nums sm:text-[13px]">
                  <span className={signClass(x.chg_1m)}>1M {spct(x.chg_1m, 1)}</span>
                  <span className={signClass(x.chg_3m)}>3M {spct(x.chg_3m, 1)}</span>
                </div>
                <div className={cx('text-[11px]', up ? 'text-pos' : 'text-neg')}>
                  {up ? '▲' : '▼'} {spct(x.vs_sma50, 1)} vs 50-day
                </div>
              </button>
            )
          })}
        </div>
        <div className="px-2 pb-1 text-[11px] text-faint sm:px-4">Click a tile to show or hide its line. Rising lines = the first ETF leads.</div>
        <div className="px-2 pb-3">
          <EChart option={option} height={phone ? 260 : 320} />
        </div>
      </Panel>
    </>
  )
}

/* ------------------------------------------------------------------------------------- sector rotation map */

const QUAD_COLOR: Record<Quadrant, 'pos' | 'warn' | 'neg' | 'accent'> = { Leading: 'pos', Weakening: 'warn', Lagging: 'neg', Improving: 'accent' }

const QUAD_TEXT: Record<Quadrant, string> = { Leading: 'text-pos', Weakening: 'text-warn', Lagging: 'text-neg', Improving: 'text-accent' }

function RotationMap({ m }: { m: EquitiesData }) {
  const p = usePalette()
  const phone = useIsPhone()
  const r = m.rrg
  const option = useMemo(() => {
    const all = r.sectors.flatMap((s) => [...s.ratio, ...s.mom]).filter((v) => Number.isFinite(v))
    const dev = Math.max(1.5, ...all.map((v) => Math.abs(v - 100))) * 1.08
    const half = Math.ceil(dev / 2) * 2
    const lo = 100 - half
    const hi = 100 + half
    const col = (q: Quadrant) => p[QUAD_COLOR[q]]
    const quadLabel = (name: string, x: number, y: number, color: string, pos: string) => ({
      value: [x, y], symbolSize: 0,
      label: { show: true, position: pos, formatter: name, color, fontWeight: 600, fontSize: phone ? 10 : 11, opacity: 0.85 },
    })
    const pad = (hi - lo) * 0.03
    return {
      ...chartBase(p, phone, (v) => num(v, 2)),
      tooltip: {
        trigger: 'item', backgroundColor: p.panel, borderColor: p.border, textStyle: { color: p.text, fontSize: 12 }, confine: true,
        formatter: (x: { data: { tip?: string } }) => x.data?.tip ?? '',
      },
      legend: { show: false },
      grid: { left: 8, right: phone ? 12 : 20, top: 16, bottom: 8, containLabel: true },
      xAxis: { type: 'value', min: lo, max: hi, interval: 2, ...axisStyle(p, phone), name: 'RS-Ratio →', nameLocation: 'end', nameGap: -60, nameTextStyle: { color: p.faint, verticalAlign: 'top', padding: [18, 0, 0, 0] }, axisLabel: { color: p.faint, formatter: (v: number) => num(v, 0) } },
      yAxis: { type: 'value', min: lo, max: hi, interval: 2, ...axisStyle(p, phone), name: 'RS-Momentum ↑', nameTextStyle: { color: p.faint, align: 'left' }, axisLabel: { color: p.faint, formatter: (v: number) => num(v, 0) } },
      series: [
        {
          type: 'scatter', data: [], silent: true,
          markArea: {
            silent: true,
            data: [
              [{ coord: [100, 100], itemStyle: { color: p.pos, opacity: 0.06 } }, { coord: [hi, hi] }],
              [{ coord: [100, lo], itemStyle: { color: p.warn, opacity: 0.06 } }, { coord: [hi, 100] }],
              [{ coord: [lo, lo], itemStyle: { color: p.neg, opacity: 0.06 } }, { coord: [100, 100] }],
              [{ coord: [lo, 100], itemStyle: { color: p.accent, opacity: 0.06 } }, { coord: [100, hi] }],
            ],
          },
          markLine: { silent: true, symbol: 'none', data: [{ xAxis: 100 }, { yAxis: 100 }], lineStyle: { color: p.border, type: 'solid' }, label: { show: false } },
        },
        {
          type: 'scatter', silent: true, z: 1,
          data: [
            quadLabel('Leading', hi - pad, hi - pad, p.pos, 'left'),
            quadLabel('Weakening', hi - pad, lo + pad, p.warn, 'left'),
            quadLabel('Lagging', lo + pad, lo + pad, p.neg, 'right'),
            quadLabel('Improving', lo + pad, hi - pad, p.accent, 'right'),
          ],
        },
        ...r.sectors.map((s) => ({
          name: s.symbol, type: 'line', smooth: 0.3, symbol: 'circle', symbolSize: 3,
          lineStyle: { width: 1.2, color: col(s.quadrant), opacity: 0.55 },
          itemStyle: { color: col(s.quadrant), opacity: 0.55 },
          emphasis: { focus: 'series' },
          data: s.ratio.map((x, i) => ({ value: [x, s.mom[i]], tip: `<b>${esc(s.symbol)}</b> ${esc(s.name)}<br/>${s.dates[i]}: RS-Ratio ${num(x, 2)}, RS-Momentum ${num(s.mom[i], 2)}` })),
        })),
        {
          type: 'scatter', symbolSize: phone ? 9 : 11, z: 5,
          data: r.sectors.map((s) => {
            const i = s.ratio.length - 1
            return {
              value: [s.ratio[i], s.mom[i]], itemStyle: { color: col(s.quadrant), borderColor: p.panel, borderWidth: 1.5 },
              label: { show: true, position: 'right', formatter: s.symbol, color: p.text, fontSize: phone ? 9 : 11, fontWeight: 600 },
              tip: `<b>${esc(s.symbol)}</b> ${esc(s.name)} · ${esc(s.quadrant)}<br/>${s.dates[i]}: RS-Ratio ${num(s.ratio[i], 2)}, RS-Momentum ${num(s.mom[i], 2)}<br/>RS vs SPY over the tail: ${spct(s.rs_chg_tail, 1)}`,
            }
          }),
        },
      ],
    }
  }, [r, p, phone])
  const rows = r.sectors
  return (
    <>
      <SectionTitle
        id="mk-rrg"
        title="Sector rotation map"
        sub={`11 SPDR sectors vs SPY, weekly, as of ${shortDate(r.as_of)}. Sectors tend to rotate clockwise: Improving → Leading → Weakening → Lagging.`}
      />
      <div className="grid gap-4 lg:grid-cols-5">
        <Panel
          className="lg:col-span-3"
          pid="equities_rrg"
          title="Relative rotation (RRG style)"
          sub={r.takeaway ?? undefined}
          about={
            <>
              Weekly closes (last session of each week, total return). RS = 100 × sector / SPY. T = RS / its {r.params.trend}-week mean.
              RS-Ratio = 100 + (T − mean of T over {r.params.norm} weeks) / stdev of T over {r.params.norm} weeks. RS-Momentum = 100 + the
              same {r.params.norm}-week z-score of the {r.params.mom_lag}-week change in RS-Ratio. Units are standard deviations around 100.
              This is an open approximation: the exact JdK RS-Ratio/RS-Momentum formula is proprietary, so values won't match commercial
              RRG charts. Tails show the last {r.params.tail} weeks; the dot is the current week. Because XLK is ~a third of SPY, a big
              tech move pushes most other sectors to the opposite side.
            </>
          }
        >
          <div className="px-2 pb-3">
            <EChart option={option} height={phone ? 340 : 420} />
          </div>
        </Panel>
        <Panel className="lg:col-span-2" pid="equities_rrg" title="Quadrants" sub="Where each sector sits this week">
          <div className="px-4 pb-4">
            <SortTable
              rows={rows}
              rowKey={(x) => x.symbol}
              initialSort="ratio"
              cols={[
                { key: 'symbol', label: 'Sector', align: 'left', render: (x) => <><span className="font-semibold text-fg">{x.symbol}</span><span className="ml-1.5 text-xs text-faint">{x.name}</span></> },
                { key: 'quadrant', label: 'Quadrant', align: 'left', render: (x) => <span className={QUAD_TEXT[x.quadrant]}>{x.quadrant}</span> },
                { key: 'ratio', label: 'Ratio', value: (x) => x.ratio[x.ratio.length - 1], render: (x) => num(x.ratio[x.ratio.length - 1], 1) },
                { key: 'mom', label: 'Mom.', value: (x) => x.mom[x.mom.length - 1], render: (x) => num(x.mom[x.mom.length - 1], 1) },
                { key: 'rs_chg_tail', label: `RS ${r.params.tail}w`, render: (x) => <span className={signClass(x.rs_chg_tail)}>{spct(x.rs_chg_tail, 1)}</span>, wide: true },
              ]}
            />
          </div>
        </Panel>
      </div>
    </>
  )
}

/* ------------------------------------------------------------------------------------- seasonality */

const MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
const DOW = ['', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri']

function Seasonality({ m }: { m: EquitiesData }) {
  const p = usePalette()
  const phone = useIsPhone()
  const s = m.season
  const cur = s.current
  const option = useMemo(() => {
    const b = chartBase(p, phone, (v) => spct(v, 2))
    return {
      ...b,
      legend: { ...b.legend },
      xAxis: catAxis(p, phone, MON),
      yAxis: { type: 'value', ...axisStyle(p, phone), axisLabel: { color: p.faint, formatter: (v: number) => spct(v, 0) } },
      series: [
        {
          name: 'Median', type: 'bar', barMaxWidth: 22,
          data: s.months.map((x) => ({ value: x.median, itemStyle: { color: x.median >= 0 ? p.pos : p.neg, opacity: cur && x.m === cur.cur_m ? 1 : 0.55 } })),
        },
        { name: 'Mean', type: 'line', data: s.months.map((x) => x.mean), symbol: 'circle', symbolSize: 5, lineStyle: { width: 0 }, itemStyle: { color: p.accent } },
        ...(cur && cur.cur_mtd !== null
          ? [{
              name: `${MON[cur.cur_m - 1]} ${m.as_of.slice(0, 4)} so far`, type: 'scatter', symbol: 'diamond', symbolSize: 12,
              data: MON.map((_, i) => (i + 1 === cur.cur_m ? cur.cur_mtd : null)), itemStyle: { color: p.warn },
            }]
          : []),
      ],
    }
  }, [s, cur, p, phone, m.as_of])
  const nh = s.next_holiday
  const nextRow = nh ? s.holidays.find((h) => h.holiday === nh.holiday) : undefined
  return (
    <>
      <SectionTitle
        id="mk-season"
        title="Seasonality"
        sub={`S&P 500 price returns (lake.silver.index_prices) since ${cur?.y0 ?? 2000}. Seasonal patterns are weak evidence: ~26 observations per month, and the spread within a month dwarfs the difference between months.`}
      />
      <div className="grid gap-4 lg:grid-cols-5">
        <Panel
          className="lg:col-span-3"
          pid="equities_seasonality"
          title="Returns by calendar month"
          sub={s.takeaway ?? undefined}
          about={
            <>
              Month return = last SPX close of the month / last close of the prior month − 1, complete months only (through{' '}
              {cur?.last_full_month}). Bars = median, dots = mean, the diamond = this month so far. "At this point" compares the
              month-to-date return with each past year's return over the same number of sessions into the same month (n ={' '}
              {cur?.hist_mtd_n}). Price return, no dividends.
            </>
          }
        >
          {cur && (
            <div className="grid grid-cols-2 gap-2 px-4 pb-2 sm:grid-cols-4">
              <MiniStat label={`${MON[cur.cur_m - 1]} so far`} value={<span className={signClass(cur.cur_mtd)}>{spct(cur.cur_mtd, 1)}</span>} sub={`${cur.cur_k} sessions`} />
              <MiniStat label="Median at this point" value={spct(cur.hist_mtd_median, 1)} sub={`up ${pct(cur.hist_mtd_up, 0)} of ${cur.hist_mtd_n} yrs`} />
              <MiniStat label={`${MON[cur.cur_m - 1]} median`} value={spct(cur.month_median, 1)} sub={`mean ${spct(cur.month_mean, 1)}`} />
              <MiniStat label={`${MON[cur.cur_m - 1]} up`} value={pct(cur.month_up, 0)} sub={`n = ${cur.month_n} years`} />
            </div>
          )}
          <div className="px-2 pb-2">
            <EChart option={option} height={phone ? 220 : 250} />
          </div>
          <div className="px-4 pb-3">
            <SortTable
              rows={s.months}
              rowKey={(x) => String(x.m)}
              minWidth={480}
              rowClass={(x) => (cur && x.m === cur.cur_m ? 'bg-accent-soft/40' : undefined)}
              cols={[
                { key: 'm', label: 'Month', align: 'left', render: (x) => <span className="font-medium text-fg">{MON[x.m - 1]}</span> },
                { key: 'n', label: 'n' },
                { key: 'mean', label: 'Mean', render: (x) => <span className={signClass(x.mean)}>{spct(x.mean, 1)}</span> },
                { key: 'median', label: 'Median', render: (x) => <span className={signClass(x.median)}>{spct(x.median, 1)}</span> },
                { key: 'up', label: '% up', render: (x) => pct(x.up, 0) },
                { key: 'best', label: 'Best', render: (x) => <>{spct(x.best, 1)} <span className="text-faint">'{String(x.best_y).slice(2)}</span></> },
                { key: 'worst', label: 'Worst', render: (x) => <>{spct(x.worst, 1)} <span className="text-faint">'{String(x.worst_y).slice(2)}</span></> },
              ]}
            />
          </div>
        </Panel>
        <div className="flex min-w-0 flex-col gap-4 lg:col-span-2">
          <Panel
            pid="equities_seasonality"
            title="Around market holidays"
            sub={
              nh && nh.date
                ? `Next closure: ${nh.holiday}, ${shortDate(nh.date)}. ${nextRow ? `The session before it rose ${pct(nextRow.before_up, 0)} of the time (mean ${spct(nextRow.before_mean, 2)}) vs ${pct(nh.all_up, 0)} for all sessions.` : ''}`
                : undefined
            }
            about={
              <>
                Closures = weekdays with no session in lake.sessions; a multi-day closure counts once. Names come from the date
                (Other = unscheduled: 9/11, state funerals, Hurricane Sandy). Before / after = SPX close-to-close return on the
                session before and after the closure. Baseline: all {nh?.all_n.toLocaleString()} sessions, mean {spct(nh?.all_mean, 2)},
                up {pct(nh?.all_up, 0)}. With n ≈ 26 per holiday, a mean of ±0.3% is within noise.
              </>
            }
          >
            <div className="px-4 pb-3">
              <SortTable
                rows={s.holidays}
                rowKey={(x) => x.holiday}
                minWidth={360}
                rowClass={(x) => (nh && x.holiday === nh.holiday ? 'bg-accent-soft/40' : undefined)}
                cols={[
                  { key: 'holiday', label: 'Holiday', align: 'left', render: (x) => <span className="text-fg">{x.holiday}</span> },
                  { key: 'n', label: 'n' },
                  { key: 'before_mean', label: 'Before', render: (x) => <span className={signClass(x.before_mean)}>{spct(x.before_mean, 2)}</span> },
                  { key: 'before_up', label: '% up', render: (x) => pct(x.before_up, 0) },
                  { key: 'after_mean', label: 'After', render: (x) => <span className={signClass(x.after_mean)}>{spct(x.after_mean, 2)}</span> },
                  { key: 'after_up', label: '% up', render: (x) => pct(x.after_up, 0), wide: true },
                ]}
              />
            </div>
          </Panel>
          <Panel
            pid="equities_seasonality"
            title="Day of the week"
            sub={(() => {
              if (!s.dow.length) return undefined
              const best = [...s.dow].sort((a, b) => b.mean - a.mean)[0]
              const sd = s.dow[0].sd
              return `Means differ by a few hundredths of a percent (best: ${DOW[best.dow]} ${spct(best.mean, 3)}), tiny next to the ~${pct(sd, 1)} daily swing: no usable edge.`
            })()}
            about={<>SPX close-to-close return by weekday since 2000. sd = standard deviation of daily returns.</>}
          >
            <div className="px-4 pb-3">
              <SortTable
                rows={s.dow}
                rowKey={(x) => String(x.dow)}
                cols={[
                  { key: 'dow', label: 'Day', align: 'left', render: (x) => <span className="text-fg">{DOW[x.dow]}</span> },
                  { key: 'n', label: 'n' },
                  { key: 'mean', label: 'Mean', render: (x) => <span className={signClass(x.mean)}>{spct(x.mean, 3)}</span> },
                  { key: 'median', label: 'Median', render: (x) => spct(x.median, 3) },
                  { key: 'up', label: '% up', render: (x) => pct(x.up, 1) },
                  { key: 'sd', label: 'sd', render: (x) => pct(x.sd, 2), wide: true },
                ]}
              />
            </div>
          </Panel>
        </div>
      </div>
    </>
  )
}
