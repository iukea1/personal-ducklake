/* Market tab "Volatility" (#/market/volatility, GET /api/market/volatility, optlab/market_volatility.py): the VIX
   term structure, 1-year gauges, VIX and its percentile, contango/backwardation, implied vs realized, VVIX/SKEW.
   New panels for this tab go in this file (and their data in optlab/market_volatility.py); see kit.tsx for the
   building blocks. */
import { useMemo, useState } from 'react'
import { num, pct, shortDate } from '../../../lib/format'
import type { MarketData, MarketHistory } from '../../../types'
import { axisStyle, EChart, useIsPhone, usePalette } from '../../EChart'
import { Card, Segmented } from '../../ui'
import {
  AboutNote, bwArea, type BwEpisode, type CboePc, CboePcPanel, chartBase, ordPct, CoverageNote, sourceColor, type SourceCoverage, firstIndex, line, MiniStat, pairs, Panel, type RangeKey, RangeSel, rangeStart,
  RangeStrip, SectionTitle, type SeamSpan, signedAreas, SortTable, sourceSeams, type TabMeta, TabBody, timeAxes, tipFmt, useMarketTab, useRange,
} from '../kit'

/** a coverage row with its series' source key (for sourceSeams) */
type KeyedCoverage = SourceCoverage & { key?: string }

export interface VolatilityData extends TabMeta {
  /** Cboe VIX-option put/call (optlab/market_cboe.py), volume 2006-, open interest 2019-10- */
  cboe_vix?: CboePc
  history: Pick<MarketHistory, 'date' | 'vix' | 'vix9d' | 'vix3m' | 'vvix' | 'skew' | 'vix_term' | 'vix_pct' | 'vvix_vix' | 'rv20' | 'vrp20'>
  backwardation: BwEpisode[]
  vol: MarketData['vol']
  corr: {
    history: { date: string[]; implied_corr: (number | null)[]; realized_corr: (number | null)[]; dispersion: (number | null)[]; index_iv: (number | null)[]; avg_iv: (number | null)[] }
    today: {
      date: string; implied_corr: number; realized_corr: number | null; dispersion: number; index_iv: number; avg_iv: number; n: number
      ic_pct: number; disp_pct: number; rc_pct: number | null; rc_start: string; ic_med: number; disp_med: number; rc_med: number; ic_1m: number | null
    } | null
    basket: { symbol: string; mcap_b: number; w: number; iv30: number; contrib: number }[]
    basket_gaps: { symbol: string; adv_b: number }[]
    basket_n: number
  }
  skew: {
    history: { date: string[]; skew: (number | null)[]; put_atm: (number | null)[]; put25: (number | null)[]; call25: (number | null)[]; atm: (number | null)[]; skew_idx: (number | null)[] }
    today: {
      date: string; skew: number; put_atm: number; put25: number; call25: number; atm: number; dte_lo: number | null; dte_hi: number | null; n: number
      skew_idx: number | null; skew_pct: number; ratio_pct: number; skew_idx_pct: number | null; skew_med: number; ratio_med: number; corr_idx: number | null; skew_1m: number | null
    } | null
  }
  /** SPX (quotes): 30-day skew and ATM IV from OptionsDX end-of-day mids, 2010-2023, and SPX 20d realized */
  spx_quotes: {
    history: { date: string[]; skew: (number | null)[]; put_atm: (number | null)[]; atm: (number | null)[]; put25: (number | null)[]; call25: (number | null)[]; rv20: (number | null)[]; vrp: (number | null)[] } | null
    stats: {
      start: string; end: string; n: number; skew_med: number; ratio_med: number; atm_med: number; vrp_med: number; vrp_neg: number; rv_med: number
      skew_max_date: string; skew_max: number; atm_max_date: string; atm_max: number
    } | null
  }
  /** every skew source as its own series (OptionsDX SPX, DoltHub SPY, Alpaca SPX / SPY snapshots, SPY trades) and
   *  the coverage note computed from them (market_volatility._skew_sources) */
  skew_sources?: {
    series: SourceSeries[]
    coverage: KeyedCoverage[]
  }
}

export interface SourceSeries {
  key: string
  label: string
  start: string
  end: string
  n: number
  history: { date: string[]; skew: (number | null)[]; put_atm: (number | null)[]; atm: (number | null)[]; rv20: (number | null)[]; vrp: (number | null)[] }
}


const pts = (v: number) => num(v, 1)

/** The skew sources' spans for sourceSeams (coverage rows carry the series key; market_volatility.coverage_note). */
function skewSpans(m: VolatilityData): SeamSpan[] {
  return (m.skew_sources?.coverage ?? []).filter((c) => c.key).map((c) => ({ key: c.key!, label: c.label, start: c.start, end: c.end }))
}

type MarkLine = { data: unknown[]; lineStyle?: unknown; label?: unknown; [k: string]: unknown }
/** sourceSeams() on a series that already has a markLine (ECharts allows one per series): one markLine whose items
    keep their own line and label styles. */
function seamsWith(seams: ReturnType<typeof sourceSeams>, own?: MarkLine) {
  const sl = seams.markLine as MarkLine | undefined
  if (!own || !sl) return { ...seams, ...(own ? { markLine: own } : {}) }
  return {
    ...seams,
    markLine: {
      ...sl,
      data: [
        ...sl.data.map((d) => ({ ...(d as object), lineStyle: sl.lineStyle, label: sl.label })),
        ...own.data.map((d) => ({ ...(d as object), lineStyle: own.lineStyle, label: own.label })),
      ],
    },
  }
}

export default function Volatility() {
  const q = useMarketTab<VolatilityData>('volatility')
  return (
    <TabBody q={q} skeleton={3}>
      {(m) => (
        <>
          <VolSection m={m} />
          <CorrSkewSection m={m} />
          <SpxQuotesSection m={m} />
          <AboutNote>
            <p>
              Volatility indexes are spot Cboe indexes (VIX9D, VIX, VIX3M, VVIX, SKEW) from lake.market_regime_daily. The lake has
              no VIX futures, VIX6M or VIX1Y, so the term structure stops at 3 months and contango here means VIX below VIX3M, not
              the futures roll. Realized vol is the S&amp;P 500's 20-session close-to-close stdev, annualized. Lake snapshot{' '}
              {m.snapshot}, built in {m.seconds.toFixed(1)} s, cached 15 minutes.
            </p>
          </AboutNote>
        </>
      )}
    </TabBody>
  )
}

/* ------------------------------------------------------------------------------------- volatility */

/* ------------------------------------------------------------------------------------- volatility */

function VolSection({ m }: { m: VolatilityData }) {
  return (
    <>
      <SectionTitle
        id="mk-vol"
        title="Volatility complex"
        sub="Cboe spot indexes from lake.market_regime_daily. Shaded spans mark sessions with VIX at or above VIX3M (an inverted, stressed curve)."
      />
      <div className="grid gap-4 lg:grid-cols-5">
        <TermCurve m={m} />
        <VolGauges m={m} />
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        <VixChart m={m} />
        <TermRatioChart m={m} />
        <VrpChart m={m} />
        <VvixChart m={m} />
        <VixPutCall m={m} />
      </div>
    </>
  )
}

function TermCurve({ m }: { m: VolatilityData }) {
  const p = usePalette()
  const phone = useIsPhone()
  const option = useMemo(() => {
    const cats = ['VIX9D · 9 days', 'VIX · 30 days', 'VIX3M · 3 months']
    const colors = [p.accent, p.bench, p.faint]
    return {
      ...chartBase(p, phone, (v) => num(v, 2)),
      tooltip: { ...chartBase(p, phone, (v) => num(v, 2)).tooltip, trigger: 'axis' },
      xAxis: { type: 'category', data: cats, boundaryGap: false, ...axisStyle(p, phone), splitLine: { show: false } },
      yAxis: { type: 'value', scale: true, ...axisStyle(p, phone) },
      series: m.vol.term.map((t, i) => ({
        name: `${t.label} (${shortDate(t.date)})`,
        type: 'line',
        data: [t.vix9d, t.vix, t.vix3m],
        symbol: 'circle',
        symbolSize: i === 0 ? 9 : 7,
        lineStyle: { width: i === 0 ? 2.4 : 1.5, color: colors[i], type: i === 2 ? [4, 3] : 'solid' },
        itemStyle: { color: colors[i], borderColor: p.panel, borderWidth: 2 },
        label: i === 0 ? { show: true, position: 'top', color: p.text, fontWeight: 600, formatter: (x: { value: number }) => num(x.value, 1) } : { show: false },
        z: 10 - i,
      })),
    }
  }, [m, p, phone])
  const t = m.vol.term[0]
  const inv = (t?.vix_term ?? 0) >= 1
  return (
    <Panel
      className="lg:col-span-3"
      pid="vol_term"
      title="VIX term structure"
      sub={
        <>
          Today vs one week and one month ago ·{' '}
          <span className={inv ? 'text-neg' : 'text-pos'}>
            {inv ? 'inverted (backwardation)' : 'upward sloping (contango)'}: VIX/VIX3M {num(t?.vix_term)}
          </span>
        </>
      }
    >
      <div className="px-2 pb-3">
        <EChart option={option} height={phone ? 230 : 270} />
      </div>
    </Panel>
  )
}

function VolGauges({ m }: { m: VolatilityData }) {
  const s = m.vol.stats
  const rows: { k: string; label: string; hint?: string; fmt: (v: number) => string }[] = [
    { k: 'vix', label: 'VIX', hint: '30-day S&P implied', fmt: (v) => num(v, 2) },
    { k: 'vix9d', label: 'VIX9D', hint: '9-day', fmt: (v) => num(v, 2) },
    { k: 'vix3m', label: 'VIX3M', hint: '3-month', fmt: (v) => num(v, 2) },
    { k: 'vix_term', label: 'VIX / VIX3M', hint: '> 1 = inverted', fmt: (v) => num(v, 3) },
    { k: 'rv20', label: 'SPX realized vol', hint: '20-day, annualized', fmt: (v) => num(v, 1) },
    { k: 'vrp20', label: 'VIX − realized', hint: 'vol points', fmt: (v) => `${v >= 0 ? '+' : ''}${num(v, 1)}` },
    { k: 'vvix', label: 'VVIX', hint: 'vol of VIX', fmt: (v) => num(v, 1) },
    { k: 'vvix_vix', label: 'VVIX / VIX', fmt: (v) => num(v, 2) },
    { k: 'skew', label: 'SKEW', hint: 'tail-risk pricing', fmt: (v) => num(v, 1) },
  ]
  return (
    <Panel className="lg:col-span-2" pid="vol_gauges" title="Where each gauge sits in its 1-year range" sub="Dot = today; tick = 1-year median; last 252 sessions.">
      <div className="grid gap-x-6 gap-y-3.5 px-4 pb-4 sm:grid-cols-2 lg:grid-cols-1 xl:grid-cols-2">
        {rows.map((r) => {
          const x = s[r.k]
          if (!x) return null
          return (
            <RangeStrip
              key={r.k}
              label={r.label}
              hint={r.hint}
              value={r.fmt(x.last)}
              last={x.last}
              pct={x.pct_1y}
              lo={x.min_1y}
              med={x.med_1y}
              hi={x.max_1y}
            />
          )
        })}
      </div>
    </Panel>
  )
}

function sliceOf(m: VolatilityData, range: RangeKey) {
  const start = rangeStart(m.as_of, range)
  return { start, i0: firstIndex(m.history.date, start) }
}

function VixChart({ m }: { m: VolatilityData }) {
  const p = usePalette()
  const phone = useIsPhone()
  const [range, setRange] = useRange('1Y')
  const option = useMemo(() => {
    const h = m.history
    const { start, i0 } = sliceOf(m, range)
    const ax = timeAxes(p, phone, (v) => num(v, 0))
    const b = chartBase(p, phone, (v) => num(v, 1))
    return {
      ...b,
      tooltip: { ...b.tooltip, valueFormatter: undefined, formatter: tipFmt([(v) => num(v, 2), (v) => pct(v, 0)]) },
      axisPointer: { link: [{ xAxisIndex: 'all' }] },
      grid: [
        { left: 8, right: phone ? 8 : 16, top: 32, height: '52%', containLabel: true },
        { left: 8, right: phone ? 8 : 16, top: '72%', bottom: 8, containLabel: true },
      ],
      xAxis: [
        { ...ax.xAxis, gridIndex: 0, axisLabel: { show: false } },
        { ...ax.xAxis, gridIndex: 1 },
      ],
      yAxis: [
        { ...ax.yAxis, gridIndex: 0, name: 'VIX', nameTextStyle: { color: p.faint, align: 'left' } },
        { ...ax.yAxis, gridIndex: 1, scale: false, min: 0, max: 1, splitNumber: 2, axisLabel: { color: p.faint, formatter: (v: number) => `${Math.round(v * 100)}` }, name: '1Y percentile', nameTextStyle: { color: p.faint, align: 'left' } },
      ],
      series: [
        line('VIX', pairs(h.date, h.vix, i0), p.warn, {
          markArea: bwArea(m, start, p),
          markLine: {
            silent: true,
            symbol: 'none',
            lineStyle: { color: p.faint, type: [3, 3], width: 1 },
            label: { color: p.faint, fontSize: 10, position: 'insideEndTop', formatter: (x: { value: number }) => `${x.value}` },
            data: [{ yAxis: 20 }, { yAxis: 30 }],
          },
        }),
        line('1Y percentile', pairs(h.date, h.vix_pct, i0), p.accent, {
          xAxisIndex: 1,
          yAxisIndex: 1,
          areaStyle: { color: p.accentSoft },
          lineStyle: { width: 1.2, color: p.accent },
        }),
      ],
    }
  }, [m, p, phone, range])
  return (
    <Panel
      pid="vix"
      title="VIX and its 1-year percentile"
      sub="Dotted lines at 20 and 30; percentile = share of the last 252 sessions at or below that close"
      right={<RangeSel value={range} onChange={setRange} />}>
      <div className="px-2 pb-3">
      <EChart option={option} height={phone ? 280 : 320} />
      </div>
    </Panel>
  )
}

function TermRatioChart({ m }: { m: VolatilityData }) {
  const p = usePalette()
  const phone = useIsPhone()
  const [range, setRange] = useRange('1Y')
  const option = useMemo(() => {
    const h = m.history
    const { start, i0 } = sliceOf(m, range)
    return {
      ...chartBase(p, phone, (v) => num(v, 3)),
      ...timeAxes(p, phone, (v) => num(v, 2)),
      series: [
      line('VIX / VIX3M', pairs(h.date, h.vix_term, i0), p.accent, {
        markArea: bwArea(m, start, p),
        markLine: {
          silent: true,
          symbol: 'none',
          lineStyle: { color: p.neg, type: [4, 3], width: 1 },
          label: { color: p.faint, fontSize: 10, position: 'insideStartTop', formatter: '1.0 · above = backwardation' },
          data: [{ yAxis: 1 }],
        },
      }),
      ],
    }
  }, [m, p, phone, range])
  const pctInv = useMemo(() => {
    const h = m.history
    const i0 = firstIndex(h.date, rangeStart(m.as_of, range))
    let n = 0
    let k = 0
    for (let i = i0; i < h.date.length; i++) {
      const v = h.vix_term[i]
      if (v === null) continue
      n++
      if (v >= 1) k++
    }
    return n ? k / n : null
  }, [m, range])
  return (
    <Panel pid="vix_term"
      title="Contango / backwardation"
      sub={`VIX ÷ VIX3M; below 1 is the normal upward-sloping curve · inverted on ${pct(pctInv, 0)} of sessions in this range`}
      right={<RangeSel value={range} onChange={setRange} />}>
      <div className="px-2 pb-3">
      <EChart option={option} height={phone ? 240 : 280} />
      </div>
    </Panel>
  )
}

function VrpChart({ m }: { m: VolatilityData }) {
  const p = usePalette()
  const phone = useIsPhone()
  const [range, setRange] = useRange('1Y')
  const option = useMemo(() => {
    const h = m.history
    const { start, i0 } = sliceOf(m, range)
    const ax = timeAxes(p, phone, (v) => num(v, 0))
    const b = chartBase(p, phone, (v) => num(v, 1))
    return {
      ...b,
      tooltip: { ...b.tooltip, valueFormatter: undefined, formatter: tipFmt([pts, pts, (v) => `${v >= 0 ? '+' : ''}${num(v, 1)}`], [3, 4]) },
      axisPointer: { link: [{ xAxisIndex: 'all' }] },
      grid: [
      { left: 8, right: phone ? 8 : 16, top: 32, height: '50%', containLabel: true },
      { left: 8, right: phone ? 8 : 16, top: '70%', bottom: 8, containLabel: true },
      ],
      xAxis: [
      { ...ax.xAxis, gridIndex: 0, axisLabel: { show: false } },
      { ...ax.xAxis, gridIndex: 1 },
      ],
      yAxis: [
      { ...ax.yAxis, gridIndex: 0, name: 'vol points', nameTextStyle: { color: p.faint, align: 'left' } },
      { ...ax.yAxis, gridIndex: 1, scale: false, splitNumber: 2, name: 'spread', nameTextStyle: { color: p.faint, align: 'left' } },
      ],
      series: [
      line('VIX (implied)', pairs(h.date, h.vix, i0), p.warn, { markArea: bwArea(m, start, p) }),
      line('SPX 20d realized', pairs(h.date, h.rv20, i0, 100), p.series[0]),
      ...signedAreas('VIX − realized', pairs(h.date, h.vrp20, i0, 100), p.pos, p.neg, 1),
      ],
    }
  }, [m, p, phone, range])
  return (
    <Panel pid="vix_vrp"
      title="Implied vs realized"
      sub="VIX against the S&P 500's 20-day realized vol; the spread (volatility risk premium) is usually positive and turns negative in shocks"
      right={<RangeSel value={range} onChange={setRange} />}>
      <div className="px-2 pb-3">
      <EChart option={option} height={phone ? 280 : 320} />
      </div>
    </Panel>
  )
}

type VvKey = 'vvix' | 'vvix_vix' | 'skew'
const VV: Record<VvKey, { label: string; sub: string; fmt: (v: number) => string }> = {
  vvix: { label: 'VVIX', sub: 'Implied vol of VIX options: how much the market expects VIX itself to move', fmt: (v) => num(v, 1) },
  vvix_vix: { label: 'VVIX / VIX', sub: 'High = vol-of-vol is rich relative to the VIX level (often a calm VIX with jumpy hedging demand)', fmt: (v) => num(v, 2) },
  skew: { label: 'SKEW', sub: 'Cboe SKEW: price of far out-of-the-money S&P puts; 100 = normal tails, higher = fatter left tail priced', fmt: (v) => num(v, 1) },
}

function VixPutCall({ m }: { m: VolatilityData }) {
  const p = usePalette()
  const c = m.cboe_vix
  if (!c?.products.length) return null
  return (
    <CboePcPanel
      className="lg:col-span-2"
      pid="vix_putcall"
      data={c}
      title="VIX options put/call volume ratio (Cboe, 2006–)"
      initialRange="1Y"
      colors={() => p.series[3]}
      seams={(start) => {
        // one publisher, two files: Cboe's vixpc.csv archive (2006-02-24..2019-10-04), then its daily statistics
        // (JSON, with open interest) from oi_start; the line marks where the chart's numbers switch files
        const x = c.products[0]
        const spans: SeamSpan[] = [
          { key: 'csv', label: 'Cboe vixpc.csv', start: x.stats.since, end: c.oi_start },
          { key: 'json', label: 'Cboe daily statistics', start: c.oi_start, end: x.stats.date },
        ]
        return sourceSeams(spans, start, p, (k) => (k === 'csv' ? p.faint : p.series[3]))
      }}
      sub={(x) =>
      `${x.stats.last?.toFixed(2) ?? '—'} VIX puts per call on ${shortDate(x.stats.date)}; 10-day ${x.stats.last_10d?.toFixed(2) ?? '—'}, the ${ordPct(x.stats.pct_10d)} percentile since ${x.stats.since.slice(0, 4)} (median ${x.stats.med?.toFixed(2) ?? '—'})${x.stats.oi_last !== null ? `; open interest ${x.stats.oi_last.toFixed(2)} (${ordPct(x.stats.oi_pct)} pct since ${x.stats.oi_since?.slice(0, 4)})` : ''}. VIX calls are crash hedges, so a low ratio means demand for volatility protection; a high one, bets on vol falling.`
      }
      about={
      <p>
        Cboe's published statistics for VIX options (lake.cboe_put_call_daily, product VIX): put volume ÷ call volume per session, 2006-02 on
        (put/call CSV to 2019-10, then the daily statistics), open interest from 2019-10-07. 10-day = the mean of the last 10 daily ratios
        (single days swing widely); percentile = share of sessions since 2006 at or below today. Personal
        research use only (Cboe's terms).
      </p>
      }
    />
  )
}

function VvixChart({ m }: { m: VolatilityData }) {
  const p = usePalette()
  const phone = useIsPhone()
  const [range, setRange] = useRange('1Y')
  const [k, setK] = useState<VvKey>('vvix')
  const option = useMemo(() => {
    const h = m.history
    const { start, i0 } = sliceOf(m, range)
    const st = m.vol.stats[k]
    return {
      ...chartBase(p, phone, VV[k].fmt),
      ...timeAxes(p, phone, (v) => num(v, k === 'vvix_vix' ? 1 : 0)),
      series: [
      line(VV[k].label, pairs(h.date, h[k], i0), p.series[3], {
        markArea: bwArea(m, start, p),
        markLine: st
          ? {
              silent: true,
              symbol: 'none',
              lineStyle: { color: p.faint, type: [3, 3], width: 1 },
              label: { color: p.faint, fontSize: 10, position: 'insideEndTop', formatter: `1Y median ${VV[k].fmt(st.med_1y)}` },
              data: [{ yAxis: st.med_1y }],
            }
          : undefined,
      }),
      ],
    }
  }, [m, p, phone, range, k])
  return (
    <Panel pid="vvix_skew"
      title="Vol of vol and tail pricing"
      sub={VV[k].sub}
      right={
        <div className="flex flex-wrap items-center gap-2">
          <div className="w-56">
            <Segmented<VvKey>
              label="Measure"
              size="sm"
              value={k}
              onChange={setK}
              options={[
                { value: 'vvix', label: 'VVIX' },
                { value: 'vvix_vix', label: 'VVIX/VIX' },
                { value: 'skew', label: 'SKEW' },
              ]}
            />
          </div>
          <RangeSel value={range} onChange={setRange} />
        </div>
      }
    >
      <div className="px-2 pb-3">
        <EChart option={option} height={phone ? 240 : 280} />
      </div>
    </Panel>
  )
}

/* ------------------------------------------------------------------------------------- correlation and skew */

const CS_RANGES: RangeKey[] = ['3M', '1Y', 'Max']

/** 0.84 -> "84th" */
function ord(x: number | null | undefined) {
  if (typeof x !== 'number' || !Number.isFinite(x)) return '—'
  const n = Math.round(x * 100)
  const t = n % 100
  const suf = t >= 11 && t <= 13 ? 'th' : ['th', 'st', 'nd', 'rd'][n % 10] ?? 'th'
  return `${n}${suf}`
}

const vp = (v: number) => `${v >= 0 ? '+' : ''}${num(v * 100, 1)}`

function CorrSkewSection({ m }: { m: VolatilityData }) {
  return (
    <>
      <SectionTitle
        id="mk-vol-corr"
        title="Correlation and skew"
        sub="What index options price beyond the level of vol: how much stocks are expected to move together, and how expensive downside protection is. Option-implied series start in Feb 2024 (the lake's option history)."
      />
      <div className="grid gap-4 lg:grid-cols-2">
        <CorrChart m={m} />
        <SkewChart m={m} />
      </div>
      <BasketPanel m={m} />
    </>
  )
}

function corrTakeaway(t: NonNullable<VolatilityData['corr']['today']>) {
  const lvl =
    t.ic_pct >= 0.8
      ? 'Index options price stocks moving together more than usual: a macro-driven tape where single-stock diversification helps less.'
      : t.ic_pct <= 0.2
        ? 'Index options price stocks moving independently: a stock-picker’s tape, typical of calm markets.'
        : 'Implied correlation sits in its usual range.'
  const rc =
    t.realized_corr === null || t.rc_pct === null
      ? ''
      : ` Sectors have actually moved ${t.rc_pct >= 0.7 ? 'closely together' : t.rc_pct <= 0.3 ? 'more independently than usual' : 'about as usual'} over the last 20 sessions (${ord(t.rc_pct)} pct since 2019).`
  return lvl + rc
}

function CorrChart({ m }: { m: VolatilityData }) {
  const p = usePalette()
  const phone = useIsPhone()
  const [range, setRange] = useRange('1Y')
  const c = m.corr
  const t = c.today
  const option = useMemo(() => {
    const h = c.history
    const i0 = firstIndex(h.date, rangeStart(m.as_of, range))
    const ax = timeAxes(p, phone, (v) => num(v, 1))
    const b = chartBase(p, phone, (v) => num(v, 2))
    return {
      ...b,
      tooltip: { ...b.tooltip, valueFormatter: undefined, formatter: tipFmt([(v) => num(v, 2), (v) => num(v, 2), vp], [3, 4]) },
      axisPointer: { link: [{ xAxisIndex: 'all' }] },
      grid: [
        { left: 8, right: phone ? 8 : 16, top: 32, height: '50%', containLabel: true },
        { left: 8, right: phone ? 8 : 16, top: '70%', bottom: 8, containLabel: true },
      ],
      xAxis: [
        { ...ax.xAxis, gridIndex: 0, axisLabel: { show: false } },
        { ...ax.xAxis, gridIndex: 1 },
      ],
      yAxis: [
        { ...ax.yAxis, gridIndex: 0, name: 'correlation', nameTextStyle: { color: p.faint, align: 'left' } },
        { ...ax.yAxis, gridIndex: 1, splitNumber: 2, axisLabel: { color: p.faint, formatter: (v: number) => num(v * 100, 0) }, name: 'dispersion (vol pts)', nameTextStyle: { color: p.faint, align: 'left' } },
      ],
      series: [
        line('Implied (SPY vs top 50)', pairs(h.date, h.implied_corr, i0), p.warn, { lineStyle: { width: 2, color: p.warn } }),
        line('Realized (11 sectors, 20d)', pairs(h.date, h.realized_corr, i0), p.series[0]),
        ...signedAreas('Dispersion', pairs(h.date, h.dispersion, i0), p.accent, p.neg, 1),
      ],
    }
  }, [c, m.as_of, p, phone, range])
  return (
    <Panel
      pid="implied_corr"
      title="Implied correlation and dispersion"
      sub={t ? corrTakeaway(t) : 'No data'}
      right={<RangeSel value={range} onChange={setRange} options={CS_RANGES} />}
      about={
        <>
          <p>
            Implied correlation ρ = (σ²<sub>SPY</sub> − Σwᵢ²σᵢ²) / ((Σwᵢσᵢ)² − Σwᵢ²σᵢ²), the Cboe-style formula, from 30-day ATM implied
            vols (lake.iv_daily, straddle approximation for every name). Basket: per session the {c.basket_n} largest US-listed common
            stocks by market cap (SEC share count × split-adjusted close), cap-weighted, one listing per issuer. Share counts must be
            recent, from a quarterly filer (drops ADRs whose counts are not per listed share) and pass a turnover sanity check.
          </p>
          <p>
            Dispersion = weighted average single-name IV − SPY IV. Realized = the mean of the 55 pairwise 20-session correlations of the
            11 SPDR sector ETFs’ daily total returns (percentile vs 2019 onward). Percentiles for the implied series are vs Feb 2024
            onward only ({c.history.date.length} sessions).
          </p>
          <p>
            Caveats: earnings inflate single-name IVs, so implied correlation dips (toward 0 in July 2026) in earnings season. ATM IVs
            ignore skew. The basket is not the S&amp;P 500 (no membership data); names the lake has no usable share count for are
            missing (listed under the basket table).
          </p>
        </>
      }
    >
      {t && (
        <div className="grid grid-cols-3 gap-2 px-4">
          <MiniStat label="Implied corr." value={num(t.implied_corr, 2)} dot={p.warn} sub={`${ord(t.ic_pct)} pct · med ${num(t.ic_med, 2)}`} />
          <MiniStat label="Realized corr." value={num(t.realized_corr, 2)} dot={p.series[0]} sub={`${ord(t.rc_pct)} pct · med ${num(t.rc_med, 2)}`} />
          <MiniStat label="Dispersion" value={vp(t.dispersion)} dot={p.accent} sub={`${ord(t.disp_pct)} pct · vol pts`} />
        </div>
      )}
      <div className="px-2 pb-3">
        <EChart option={option} height={phone ? 280 : 300} />
      </div>
    </Panel>
  )
}

function skewTakeaway(t: NonNullable<VolatilityData['skew']['today']>) {
  const lvl =
    t.skew_pct >= 0.8
      ? 'Downside protection is expensive: SPY puts carry an unusually large premium over calls.'
      : t.skew_pct <= 0.2
        ? 'Downside protection is cheap relative to upside: put skew is unusually flat.'
        : 'Put skew is in its usual range.'
  return `${lvl} 25Δ put IV ${pct(t.put25, 1)} vs call ${pct(t.call25, 1)} (${ord(t.skew_pct)} pct since Feb 2024).`
}

type SkKey = 'skew' | 'put_atm'
function SkewChart({ m }: { m: VolatilityData }) {
  const p = usePalette()
  const phone = useIsPhone()
  const [range, setRange] = useRange('1Y')
  const [k, setK] = useState<SkKey>('skew')
  const s = m.skew
  const t = s.today
  const option = useMemo(() => {
    const h = s.history
    const i0 = firstIndex(h.date, rangeStart(m.as_of, range))
    const ax = timeAxes(p, phone, (v) => num(v, 0))
    const fmt0 = k === 'skew' ? vp : (v: number) => num(v, 3)
    const b = chartBase(p, phone, fmt0)
    const med = k === 'skew' ? t?.skew_med : t?.ratio_med
    return {
      ...b,
      tooltip: { ...b.tooltip, valueFormatter: undefined, formatter: tipFmt([fmt0, (v) => num(v, 1)]) },
      axisPointer: { link: [{ xAxisIndex: 'all' }] },
      grid: [
        { left: 8, right: phone ? 8 : 16, top: 32, height: '50%', containLabel: true },
        { left: 8, right: phone ? 8 : 16, top: '70%', bottom: 8, containLabel: true },
      ],
      xAxis: [
        { ...ax.xAxis, gridIndex: 0, axisLabel: { show: false } },
        { ...ax.xAxis, gridIndex: 1 },
      ],
      yAxis: [
        {
          ...ax.yAxis, gridIndex: 0, name: k === 'skew' ? 'put − call (vol pts)' : 'put IV / ATM IV', nameTextStyle: { color: p.faint, align: 'left' },
          axisLabel: { color: p.faint, formatter: (v: number) => (k === 'skew' ? num(v * 100, 0) : num(v, 2)) },
        },
        { ...ax.yAxis, gridIndex: 1, splitNumber: 2, name: 'Cboe SKEW', nameTextStyle: { color: p.faint, align: 'left' } },
      ],
      series: [
        line(k === 'skew' ? '25Δ put − call IV' : '25Δ put / ATM IV', pairs(h.date, h[k], i0), p.neg, {
          lineStyle: { width: 1.8, color: p.neg },
          markLine: med === undefined ? undefined : {
            silent: true, symbol: 'none', lineStyle: { color: p.faint, type: [3, 3], width: 1 },
            label: { color: p.faint, fontSize: 10, position: 'insideEndTop', formatter: `median ${fmt0(med)}` },
            data: [{ yAxis: med }],
          },
        }),
        line('Cboe SKEW', pairs(h.date, h.skew_idx, i0), p.series[3], { xAxisIndex: 1, yAxisIndex: 1 }),
      ],
    }
  }, [s, t, m.as_of, p, phone, range, k])
  return (
    <Panel
      pid="spy_skew"
      title="SPY put skew (30-day)"
      sub={t ? skewTakeaway(t) : 'No data'}
      right={
        <div className="flex flex-wrap items-center gap-2">
          <div className="w-44">
            <Segmented<SkKey> label="Skew measure" size="sm" value={k} onChange={setK} options={[{ value: 'skew', label: 'Put − call' }, { value: 'put_atm', label: 'Put / ATM' }]} />
          </div>
          <RangeSel value={range} onChange={setRange} options={CS_RANGES} />
        </div>
      }
      about={
        <>
          <p>
            Each session: every SPY option bar that traded (volume ≥ 1, close ≥ $0.05), 7–75 days to expiry, out of the money (puts at
            or below 1.02× spot, calls at or above 0.98×). IV and delta by Black-Scholes-Merton (the backtester’s method, computed in the lake table spy_skew_daily) with spot = SPY’s
            raw close, r = the Treasury curve at each expiry, q = SPY’s trailing-12-month dividend yield. Per expiry, IV is interpolated
            in |delta| at 0.25 (put and call) and 0.50 (ATM, the mean of both); the 30-day value is interpolated in total variance between
            the nearest expiries on each side of 30 days (today {t?.dte_lo ?? '—'} and {t?.dte_hi ?? '—'} days, {t?.n.toLocaleString() ?? '—'} contracts).
          </p>
          <p>
            Closes are last trades, not end-of-day quotes, so single days are noisy. Cboe SKEW prices far out-of-the-money S&amp;P tails
            rather than 25-delta options; it moves differently (correlation with this skew {num(t?.corr_idx, 2)} since Feb 2024). Today’s
            SKEW is at its {ord(t?.skew_idx_pct)} pct over the same window.
          </p>
        </>
      }
    >
      {t && (
        <div className="grid grid-cols-2 gap-2 px-4 sm:grid-cols-4">
          <MiniStat label="25Δ put IV" value={pct(t.put25, 1)} dot={p.neg} />
          <MiniStat label="ATM IV" value={pct(t.atm, 1)} />
          <MiniStat label="25Δ call IV" value={pct(t.call25, 1)} />
          <MiniStat label="Put / ATM" value={num(t.put_atm, 2)} sub={`${ord(t.ratio_pct)} pct`} />
        </div>
      )}
      <div className="px-2 pb-3">
        <EChart option={option} height={phone ? 280 : 300} />
      </div>
    </Panel>
  )
}

function BasketPanel({ m }: { m: VolatilityData }) {
  const c = m.corr
  const [all, setAll] = useState(false)
  const rows = all ? c.basket : c.basket.slice(0, 12)
  const top10 = c.basket.slice(0, 10).reduce((a, r) => a + r.w, 0)
  const hi = [...c.basket].sort((a, b) => b.iv30 - a.iv30)[0]
  return (
    <Panel
      pid="corr_basket"
      title="The correlation basket today"
      sub={`${c.basket.length} names; the top 10 carry ${pct(top10, 0)} of the weight. Highest IV: ${hi ? `${hi.symbol} ${pct(hi.iv30, 0)}` : '—'}. Contribution = weight × IV (what each name adds to the weighted average IV).`}
      right={
        <button type="button" onClick={() => setAll(!all)} className="min-h-9 rounded-md border border-line px-2.5 text-xs text-muted hover:text-fg sm:min-h-7">
          {all ? 'Show top 12' : `Show all ${c.basket.length}`}
        </button>
      }
    >
      <div className="px-4 pb-2">
        <SortTable
          rows={rows}
          rowKey={(r) => r.symbol}
          initialSort="w"
          cols={[
            { key: 'symbol', label: 'Ticker', align: 'left', render: (r) => <span className="font-semibold">{r.symbol}</span> },
            { key: 'mcap_b', label: 'Mkt cap', render: (r) => `$${r.mcap_b >= 1000 ? `${num(r.mcap_b / 1000, 2)}T` : `${num(r.mcap_b, 0)}B`}`, wide: true },
            { key: 'w', label: 'Weight', render: (r) => pct(r.w, 1) },
            { key: 'iv30', label: 'IV30', render: (r) => pct(r.iv30, 1) },
            { key: 'contrib', label: 'Contrib.', render: (r) => num(r.contrib * 100, 2), title: 'weight × IV, vol points' },
          ]}
        />
        <p className="mt-2 text-[11px] leading-relaxed text-faint">
          Heavily traded names left out (no usable SEC share count in the lake, or a foreign filer):{' '}
          {c.basket_gaps.length ? c.basket_gaps.map((g) => g.symbol).join(', ') : 'none'}.
        </p>
      </div>
    </Panel>
  )
}

/* ------------------------------------------------------------------------------------- SPX (quotes), 2010-2023 */

const yr = (d: string | undefined) => (d ? d.slice(0, 4) : '—')
const srcName = (x: SourceSeries) => `${x.label} ${yr(x.start)}–${x.key === 'optionsdx' ? yr(x.end) : ''}`

function SpxQuotesSection({ m }: { m: VolatilityData }) {
  const x = m.spx_quotes
  const span = x.stats ? `${yr(x.stats.start)}–${yr(x.stats.end)}` : '2010–2023'
  return (
    <>
      <SectionTitle
        id="mk-vol-spx-quotes"
        title={`SPX and SPY skew by data source, since ${span.slice(0, 4)}`}
        sub="Each source is its own series and colour, never stitched: SPX quotes from OptionsDX (2010–2023), SPY quotes from DoltHub (2020–), Alpaca’s indicative snapshots once they exist, and SPY option trades (2024–), all through the same 30-day skew method. Lines break where a source has no data. Derived aggregates only."
      />
      {x.history && x.stats ? (
        <div className="grid gap-4 lg:grid-cols-2">
          <SpxSkewChart m={m} />
          <SpxIvRvChart m={m} />
        </div>
      ) : (
        <Card className="px-4 py-3 text-sm text-muted">No SPX quote history in the lake (lake.optionsdx_spx_quotes is empty).</Card>
      )}
    </>
  )
}

type SxKey = 'skew' | 'atm'
function SpxSkewChart({ m }: { m: VolatilityData }) {
  const p = usePalette()
  const phone = useIsPhone()
  const [k, setK] = useState<SxKey>('skew')
  const h = m.spx_quotes.history!
  const st = m.spx_quotes.stats!
  const others = useMemo(() => (m.skew_sources?.series ?? []).filter((x) => x.key !== 'optionsdx'), [m.skew_sources])
  const spans = useMemo(() => skewSpans(m), [m])
  const option = useMemo(() => {
    const sp = m.skew.history
    const fmt = (v: number) => (k === 'skew' ? vp(v) : pct(v, 1))
    const b = chartBase(p, phone, fmt)
    const med = k === 'skew' ? st.skew_med : st.atm_med
    return {
      ...b,
      tooltip: { ...b.tooltip, valueFormatter: undefined, formatter: tipFmt([fmt]) },
      ...timeAxes(p, phone, (v) => num(v * 100, 0)),
      series: [
        line(`SPX quotes (OptionsDX) ${yr(st.start)}–${yr(st.end)}`, pairs(h.date, h[k], 0), p.neg, {
          lineStyle: { width: 1.2, color: p.neg },
          ...seamsWith(sourceSeams(spans, null, p), {
            silent: true, symbol: 'none', lineStyle: { color: p.faint, type: [3, 3], width: 1 },
            label: { color: p.faint, fontSize: 10, position: 'insideStartTop', formatter: `SPX median ${fmt(med)}` },
            data: [{ yAxis: med }],
          }),
        }),
        ...others.map((x) => {
          const c = sourceColor(p, x.key)
          return line(srcName(x), pairs(x.history.date, x.history[k], 0), c, { lineStyle: { width: 1.2, color: c }, showSymbol: x.n < 4 })
        }),
        ...(others.some((x) => x.key === 'trades') ? [] : [line(`SPY (trades) ${yr(sp.date[0])}–`, pairs(sp.date, sp[k], 0), p.accent, { lineStyle: { width: 1.2, color: p.accent } })]),
      ],
    }
  }, [h, st, m.skew.history, others, spans, p, phone, k])
  return (
    <Panel
      pid="spx_skew_sources"
      title={k === 'skew' ? 'SPX put skew since 2010 (30-day)' : 'SPX ATM implied vol since 2010 (30-day)'}
      sub={
        k === 'skew'
          ? `25Δ put − call IV: SPX quotes (OptionsDX) median ${vp(st.skew_med)} vol pts ${yr(st.start)}–${yr(st.end)}, widest ${vp(st.skew_max)} on ${st.skew_max_date?.slice(0, 10)}; put/ATM median ${num(st.ratio_med, 2)}. Other sources are separate lines.`
          : `50Δ IV: SPX quotes (OptionsDX) median ${pct(st.atm_med, 1)} ${yr(st.start)}–${yr(st.end)}, peak ${pct(st.atm_max, 0)} on ${st.atm_max_date?.slice(0, 10)}. Other sources are separate lines.`
      }
      right={
        <div className="w-44">
          <Segmented<SxKey> label="Measure" size="sm" value={k} onChange={setK} options={[{ value: 'skew', label: 'Put − call' }, { value: 'atm', label: 'ATM IV' }]} />
        </div>
      }
      about={
        <>
          <p>
            SPX (quotes), {st.n.toLocaleString()} sessions {st.start?.slice(0, 10)} to {st.end?.slice(0, 10)}: lake.optionsdx_spx_quotes, every two-sided quote
            (bid &gt; 0, mid ≥ 0.05) 14–60 days out and out of the money (puts at or below 1.02× the 16:00 index level, calls at or above
            0.98×). IV and delta solved from the mid by Black-Scholes-Merton with r = the Treasury curve at each expiry and q = SPY’s
            trailing-12-month dividends ÷ (SPX ÷ 10); then the SPY method: per expiry, IV interpolated in |delta| at 0.25 and 0.50, and the
            30-day value in total variance between the nearest expiries around 30 days.
          </p>
          <p>
            SPY quotes (DoltHub): lake.dolthub_option_quotes, a narrow end-of-day chain (about 3 expiries × 11 strikes near spot), S =
            SPY’s close. A day whose quoted deltas don’t bracket 25Δ and 50Δ within an expiry is skipped (no extrapolation), and a day
            needs at least 8 contracts with an IV. Alpaca snapshots (lake.options_eod, indicative feed, not OPRA, 15:30 ET) use the
            same rules once rows exist. SPY (trades) is the series in the panel above (lake.spy_skew_daily, option closes, from Feb
            2024). The sources differ in underlying and price type, so compare levels loosely: quote mids are less noisy than last trades.
          </p>
        </>
      }
    >
      <div className="px-2 pb-1">
        <EChart option={option} height={phone ? 260 : 300} />
      </div>
      <CoverageNote items={m.skew_sources?.coverage ?? []} />
    </Panel>
  )
}

function SpxIvRvChart({ m }: { m: VolatilityData }) {
  const p = usePalette()
  const phone = useIsPhone()
  const h = m.spx_quotes.history!
  const st = m.spx_quotes.stats!
  const others = useMemo(() => (m.skew_sources?.series ?? []).filter((x) => x.key !== 'optionsdx'), [m.skew_sources])
  const realized = useMemo(() => {
    // one realized line over every source's dates (the same SPX 20d series, so joining it is not stitching)
    const byDate = new Map<string, number | null>()
    for (const x of [{ history: h }, ...others]) x.history.date.forEach((d, i) => { if (x.history.rv20[i] !== null && x.history.rv20[i] !== undefined) byDate.set(d, x.history.rv20[i]) })
    const rows = [...byDate.entries()].sort((a, b) => (a[0] < b[0] ? -1 : 1))
    const out: [string, number | null][] = []
    rows.forEach(([d, v], i) => {      // break the line where no source has data (> 10 days)
      if (i && Date.parse(d) - Date.parse(rows[i - 1][0]) > 10 * 864e5) out.push([d, null])
      out.push([d, v === null ? null : v * 100])
    })
    return out
  }, [h, others])
  const spans = useMemo(() => skewSpans(m), [m])
  const option = useMemo(() => {
    const n = 2 + others.length
    const signed = (v: number) => `${v >= 0 ? '+' : ''}${num(v, 1)}`
    const ax = timeAxes(p, phone, (v) => num(v, 0))
    const b = chartBase(p, phone, (v) => num(v, 1))
    return {
      ...b,
      tooltip: {
        ...b.tooltip, valueFormatter: undefined,
        formatter: tipFmt([...Array(n).fill(pts), ...Array(1 + others.length).fill(signed)]),
      },
      axisPointer: { link: [{ xAxisIndex: 'all' }] },
      grid: [
        { left: 8, right: phone ? 8 : 16, top: phone ? 120 : 72, height: phone ? '32%' : '44%', containLabel: true },
        { left: 8, right: phone ? 8 : 16, top: '70%', bottom: 8, containLabel: true },
      ],
      xAxis: [
        { ...ax.xAxis, gridIndex: 0, axisLabel: { show: false } },
        { ...ax.xAxis, gridIndex: 1 },
      ],
      yAxis: [
        { ...ax.yAxis, gridIndex: 0, name: 'vol points', nameTextStyle: { color: p.faint, align: 'left' } },
        { ...ax.yAxis, gridIndex: 1, scale: false, splitNumber: 2, name: 'spread', nameTextStyle: { color: p.faint, align: 'left' } },
      ],
      series: [
        line('SPX ATM IV, quotes (OptionsDX)', pairs(h.date, h.atm, 0, 100), p.neg, { lineStyle: { width: 1.2, color: p.neg }, ...sourceSeams(spans, null, p) }),
        ...others.map((x) => {
          const c = sourceColor(p, x.key)
          return line(`${x.label} ATM IV`, pairs(x.history.date, x.history.atm, 0, 100), c, { lineStyle: { width: 1.2, color: c }, showSymbol: x.n < 4 })
        }),
        line('SPX realized 20d', realized, p.faint, { lineStyle: { width: 1, color: p.faint } }),
        line('SPX IV − realized (OptionsDX)', pairs(h.date, h.vrp, 0, 100), p.neg, {
          xAxisIndex: 1, yAxisIndex: 1, lineStyle: { width: 1, color: p.neg },
          markLine: { silent: true, symbol: 'none', data: [{ yAxis: 0 }], lineStyle: { color: 'rgba(128,128,128,.55)', type: 'solid' }, label: { show: false } },
        }),
        ...others.map((x) => {
          const c = sourceColor(p, x.key)
          return { ...line(`${x.label} IV − realized`, pairs(x.history.date, x.history.vrp, 0, 100), c, { lineStyle: { width: 1, color: c }, showSymbol: x.n < 4 }), xAxisIndex: 1, yAxisIndex: 1 }
        }),
      ],
    }
  }, [h, others, realized, spans, p, phone])
  return (
    <Panel
      pid="spx_iv_rv_sources"
      title={`SPX/SPY implied vs realized by source, ${yr(st.start)}–`}
      sub={`30-day ATM IV per source against the S&P 500's 20-day realized vol. OptionsDX SPX: median spread ${st.vrp_med >= 0 ? '+' : ''}${num(st.vrp_med * 100, 1)} vol pts; implied sat below realized on ${pct(st.vrp_neg, 0)} of sessions.`}
      about={
        <p>
          Implied = the SPX (quotes) ATM series of this section (50-delta IV interpolated to 30 days, OptionsDX mids). Realized =
          the S&amp;P 500’s 20-session close-to-close stdev, annualized (lake.market_regime_daily, the same series as “Implied vs
          realized” above). ATM IV runs a few points below VIX, which also prices the out-of-the-money puts, so this spread is smaller
          than VIX − realized. The other sources are separate lines (bottom: each one’s IV − realized); the coverage line lists
          every source’s range and gaps.
        </p>
      }
    >
      <div className="px-2 pb-1">
        <EChart option={option} height={phone ? 360 : 320} />
      </div>
      <CoverageNote items={m.skew_sources?.coverage ?? []} />
    </Panel>
  )
}
