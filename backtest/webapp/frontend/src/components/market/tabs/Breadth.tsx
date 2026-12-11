/* Market tab "Breadth" (#/market/breadth, GET /api/market/breadth, optlab/market_breadth.py): how many US common
   stocks take part in the index's move. % above the 50/200-day average, the advance/decline line, new 52-week highs
   minus lows, the McClellan oscillator and summation index, summary tiles with percentiles vs history and the size of
   the universe. The per-session counts come from the gold table lake.market_breadth_daily; every series is DuckDB SQL. */
import { useMemo, type ReactNode } from 'react'
import { int, longDate, num, pct, shortDate } from '../../../lib/format'
import { axisStyle, useIsPhone, usePalette, type Palette } from '../../EChart'
import { cx } from '../../ui'
import {
  AboutNote, chartBase, ChartCard, firstIndex, line, pairs, rangeStart, SectionTitle, signedAreas, StatTile, type TabMeta, TabBody,
  timeAxes, tipFmt, useMarketTab, useRange, type RangeKey,
} from '../kit'

interface TileStat {
  last: number | null
  pct_hist: number | null
  n: number
  since: string
  min: number | null
  med: number | null
  max: number | null
}

export interface BreadthData extends TabMeta {
  series: {
    date: string[]
    pct50: (number | null)[]
    pct200: (number | null)[]
    ad_line: (number | null)[]
    nh: (number | null)[]
    nl: (number | null)[]
    nhnl_pct: (number | null)[]
    osc: (number | null)[]
    summation: (number | null)[]
    spx: (number | null)[]
  }
  universe: { date: string[]; n: number[] }
  tiles: Record<'pct50' | 'pct200' | 'nhnl_pct' | 'osc' | 'summation' | 'net_1m', TileStat>
  today: {
    date: string
    n: number
    adv: number
    dec: number
    nh: number | null
    nl: number | null
    spx_dd52: number | null
    spx_3m: number | null
    net_3m: number | null
    d_pct200_1m: number | null
    spx_vs200: number | null
    spx_hi: string | null
    ad_hi: string | null
    spx_hi_ago: number | null
    ad_hi_ago: number | null
  }
  takeaway: string
  tone: 'pos' | 'neg' | 'warn' | 'neutral'
  params: { min_price: number; min_dv20: number; ema_fast: number; ema_slow: number; first_date: string | null }
}

const ord = (p: number | null | undefined) => {
  if (p === null || p === undefined) return '—'
  const n = Math.round(p * 100)
  const s = n % 100 >= 11 && n % 100 <= 13 ? 'th' : ['th', 'st', 'nd', 'rd'][n % 10] ?? 'th'
  return `${n}${s}`
}
const sgn = (v: number, d = 0) => `${v > 0 ? '+' : ''}${num(v, d)}`

export default function Breadth() {
  const q = useMarketTab<BreadthData>('breadth')
  return (
    <TabBody q={q} skeleton={3}>
      {(m) => (
        <>
          <SectionTitle
            id="mk-br"
            title="Stock-market breadth"
            pid="breadth_summary"
            sub={`How many US common stocks take part in the index's move: ${int(m.today.n)} stocks qualified on ${longDate(m.as_of)} (close ≥ $${m.params.min_price}, 20-day dollar volume ≥ $${m.params.min_dv20 / 1e6}M). History from 2016.`}
          />
          <Headline m={m} />
          <Tiles m={m} />
          <div className="grid gap-4 lg:grid-cols-2">
            <PctAboveChart m={m} />
            <AdLineChart m={m} />
            <HighsLowsChart m={m} />
            <McClellanChart m={m} />
          </div>
          <UniverseChart m={m} />
          <AboutNote>
            <p>
              Universe: US common stocks from lake.security_master, point in time. Out: ETFs, ETNs and funds (Yahoo quote type,
              lake.fund_profiles, unclassified symbols listed on ARCA/BATS), warrants, units, rights, preferreds, notes, SPACs,
              test symbols and anything that isn't 1–5 letters with an optional class letter (BRK.B stays). A stock counts on a
              session if it traded, closed at $5 or more and averaged at least $1M a day over 20 sessions. Delisted stocks count
              while they traded, so there's no survivorship bias. Prices are split-adjusted closes (lake.prices_adjusted.close_adj).
              The name rules can't classify every delisted symbol perfectly, and MLPs (“common units”) are left out.
            </p>
            <p>
              Lake snapshot {m.snapshot}, built in {m.seconds.toFixed(1)} s (gold market_breadth_daily), cached 15 minutes.
            </p>
          </AboutNote>
        </>
      )}
    </TabBody>
  )
}

/* ------------------------------------------------------------------------------------- headline + tiles */

function Headline({ m }: { m: BreadthData }) {
  const t = m.today
  const bar = m.tone === 'neg' ? 'bg-neg' : m.tone === 'warn' ? 'bg-warn' : m.tone === 'pos' ? 'bg-pos' : 'bg-line-strong'
  return (
    <div className="relative overflow-hidden rounded-xl border border-line bg-panel px-4 py-3 sm:px-5">
      <div className={cx('absolute inset-y-0 left-0 w-1', bar)} aria-hidden="true" />
      <div className="text-[11px] font-medium tracking-wide text-faint uppercase">Breadth vs the index · {longDate(m.as_of)}</div>
      <p className="mt-1 text-sm text-fg sm:text-[15px]">{m.takeaway}</p>
      <p className="mt-1 text-xs text-muted">
        Today {int(t.adv)} advanced and {int(t.dec)} declined; {int(t.nh)} new 52-week highs vs {int(t.nl)} new lows. S&amp;P 500{' '}
        {t.spx_dd52 !== null ? `${(t.spx_dd52 * 100).toFixed(1)}% from its 52-week high` : ''}
        {t.spx_hi && t.ad_hi ? ` (index high ${shortDate(t.spx_hi)}, A/D line high ${shortDate(t.ad_hi)})` : ''}.
      </p>
    </div>
  )
}

function Tiles({ m }: { m: BreadthData }) {
  const s = m.series
  const T = m.tiles
  const tail = (v: (number | null)[], k = 63) => v.slice(-k)
  const since = (x: TileStat) => `${ord(x.pct_hist)} pct since ${x.since.slice(0, 4)}`
  const tiles: { label: string; value: string; sub: ReactNode; spark?: (number | null)[] }[] = [
    { label: '% above 200-day', value: pct(T.pct200.last, 0), sub: `${since(T.pct200)} · 1M ${m.today.d_pct200_1m !== null ? sgn(m.today.d_pct200_1m * 100, 0) : '—'} pts`, spark: tail(s.pct200) },
    { label: '% above 50-day', value: pct(T.pct50.last, 0), sub: since(T.pct50), spark: tail(s.pct50) },
    { label: 'New highs − lows', value: `${sgn((T.nhnl_pct.last ?? 0) * 100, 1)}%`, sub: `${int(m.today.nh)} highs, ${int(m.today.nl)} lows · ${ord(T.nhnl_pct.pct_hist)} pct`, spark: tail(s.nhnl_pct) },
    { label: 'McClellan osc.', value: T.osc.last === null ? '—' : sgn(T.osc.last, 1), sub: since(T.osc), spark: tail(s.osc) },
    { label: 'Summation index', value: T.summation.last === null ? '—' : sgn(T.summation.last, 0), sub: since(T.summation), spark: tail(s.summation, 126) },
    {
      label: 'Net advances, 1M',
      value: `${sgn((T.net_1m.last ?? 0) * 100, 1)}%`,
      sub: `avg daily (adv − dec) / (adv + dec) · ${ord(T.net_1m.pct_hist)} pct`,
    },
  ]
  return (
    <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
      {tiles.map((t) => (
        <StatTile key={t.label} label={t.label} value={t.value} sub={t.sub} spark={t.spark} />
      ))}
    </div>
  )
}

/* ------------------------------------------------------------------------------------- charts */

function sliceOf(m: BreadthData, range: RangeKey) {
  const start = rangeStart(m.as_of, range)
  return { start, i0: firstIndex(m.series.date, start) }
}

/** Two stacked grids sharing the x axis: top (index 0) and bottom (index 1). */
function twoGrids(p: Palette, phone: boolean, topFmt: (v: number) => string, botFmt: (v: number) => string, topName: string, botName: string, split = '56%') {
  const ax = timeAxes(p, phone, topFmt)
  const nameStyle = { color: p.faint, align: 'left' as const }
  return {
    axisPointer: { link: [{ xAxisIndex: 'all' }] },
    grid: [
      { left: 8, right: phone ? 8 : 16, top: 32, height: split, containLabel: true },
      { left: 8, right: phone ? 8 : 16, top: `${parseInt(split) + 16}%`, bottom: 8, containLabel: true },
    ],
    xAxis: [
      { ...ax.xAxis, gridIndex: 0, axisLabel: { show: false } },
      { ...ax.xAxis, gridIndex: 1 },
    ],
    yAxis: [
      { ...ax.yAxis, gridIndex: 0, name: topName, nameTextStyle: nameStyle },
      { ...ax.yAxis, gridIndex: 1, splitNumber: 2, min: 'dataMin', max: 'dataMax', axisLabel: { color: p.faint, formatter: botFmt }, name: botName, nameTextStyle: nameStyle },
    ],
  }
}

function PctAboveChart({ m }: { m: BreadthData }) {
  const p = usePalette()
  const phone = useIsPhone()
  const [range, setRange] = useRange('5Y')
  const option = useMemo(() => {
    const s = m.series
    const { i0 } = sliceOf(m, range)
    const g = twoGrids(p, phone, (v) => `${Math.round(v * 100)}%`, (v) => num(v, 0), '% of stocks above', 'S&P 500', '58%')
    const b = chartBase(p, phone, (v) => pct(v, 0))
    return {
      ...b,
      ...g,
      tooltip: { ...b.tooltip, valueFormatter: undefined, formatter: tipFmt([(v) => pct(v, 1), (v) => pct(v, 1), (v) => num(v, 0)]) },
      yAxis: [{ ...g.yAxis[0], scale: false, min: 0, max: 1 }, g.yAxis[1]],
      series: [
        line('200-day', pairs(s.date, s.pct200, i0), p.series[0], {
          lineStyle: { width: 1.8, color: p.series[0] },
          markLine: { silent: true, symbol: 'none', data: [{ yAxis: 0.5 }], lineStyle: { color: p.border, type: 'dashed' }, label: { show: false } },
        }),
        line('50-day', pairs(s.date, s.pct50, i0), p.series[1], { lineStyle: { width: 1.2, color: p.series[1] } }),
        line('S&P 500', pairs(s.date, s.spx, i0), p.bench, { xAxisIndex: 1, yAxisIndex: 1 }),
      ],
    }
  }, [m, p, phone, range])
  const T = m.tiles
  const take =
    T.pct200.last !== null && T.pct50.last !== null
      ? `${pct(T.pct200.last, 0)} above the 200-day (${ord(T.pct200.pct_hist)} percentile since ${T.pct200.since.slice(0, 4)}, median ${pct(T.pct200.med, 0)}); ${pct(T.pct50.last, 0)} above the 50-day.`
      : '—'
  return (
    <ChartCard
      pid="breadth_pct_above"
      title="% of stocks above their 50- and 200-day averages"
      sub={take}
      range={[range, setRange]}
      option={option}
      height={[300, 340]}
      about={
        <>
          Share of the day's qualifying stocks whose split-adjusted close is above its 50- or 200-session simple average (a
          stock needs 50/200 sessions of history to count). Dashed line = 50%. The S&amp;P 500 (price, lake.silver.index_prices)
          is in the lower panel. Above ~70% is broad strength; below ~30% is broad weakness.
        </>
      }
    />
  )
}

function AdLineChart({ m }: { m: BreadthData }) {
  const p = usePalette()
  const phone = useIsPhone()
  const [range, setRange] = useRange('1Y')
  const option = useMemo(() => {
    const s = m.series
    const { i0 } = sliceOf(m, range)
    const b = chartBase(p, phone, (v) => num(v, 0))
    const ax = timeAxes(p, phone, (v) => (Math.abs(v) >= 1000 ? `${Math.round(v / 1000)}k` : num(v, 0)))
    return {
      ...b,
      legend: { ...b.legend },
      tooltip: { ...b.tooltip, valueFormatter: undefined, formatter: tipFmt([(v) => int(v), (v) => num(v, 0)]) },
      grid: { ...b.grid, right: phone ? 8 : 16 },
      xAxis: ax.xAxis,
      yAxis: [
        { ...ax.yAxis },
        { ...ax.yAxis, position: 'right', splitLine: { show: false }, axisLabel: { color: p.faint, formatter: (v: number) => num(v, 0) } },
      ],
      series: [
        line('A/D line', pairs(s.date, s.ad_line, i0), p.accent, { lineStyle: { width: 1.8, color: p.accent } }),
        line('S&P 500', pairs(s.date, s.spx, i0), p.bench, { yAxisIndex: 1, lineStyle: { width: 1.2, color: p.bench } }),
      ],
    }
  }, [m, p, phone, range])
  const t = m.today
  const take =
    t.spx_hi && t.ad_hi
      ? t.ad_hi_ago !== null && t.spx_hi_ago !== null && t.ad_hi_ago - t.spx_hi_ago >= 21
        ? `The A/D line peaked ${shortDate(t.ad_hi)}, ${t.ad_hi_ago - t.spx_hi_ago} sessions before the S&P's 52-week high (${shortDate(t.spx_hi)}): the average stock rolled over first.`
        : t.ad_hi_ago !== null && t.spx_hi_ago !== null && t.spx_hi_ago - t.ad_hi_ago >= 21
          ? `The A/D line made a 52-week high ${shortDate(t.ad_hi)}, after the S&P's (${shortDate(t.spx_hi)}): the average stock is leading the index.`
          : `The A/D line and the S&P set their 52-week highs close together (${shortDate(t.ad_hi)} and ${shortDate(t.spx_hi)}).`
      : '—'
  return (
    <ChartCard
      pid="breadth_ad_line"
      title="Advance/decline line vs S&P 500"
      sub={take}
      range={[range, setRange]}
      option={option}
      height={[260, 340]}
      about={
        <>
          Running total of (advancers − decliners) across the day's qualifying stocks, from 2016-01-05 (its level is arbitrary;
          read the direction). Advance = split-adjusted close above the previous session's. The universe grew from ~2.5k to ~3.3k
          stocks (chart below), which tilts the slope a little; compare turns, not slopes across years. S&amp;P 500 on the right axis.
        </>
      }
    />
  )
}

function HighsLowsChart({ m }: { m: BreadthData }) {
  const p = usePalette()
  const phone = useIsPhone()
  const [range, setRange] = useRange('1Y')
  const option = useMemo(() => {
    const s = m.series
    const { i0 } = sliceOf(m, range)
    const g = twoGrids(p, phone, (v) => num(v, 0), (v) => `${Math.round(v * 100)}%`, 'Stocks', 'Net, % of universe', '50%')
    const b = chartBase(p, phone, (v) => num(v, 0))
    const bars = (name: string, vals: (number | null)[], sign: number, color: string) => ({
      name,
      type: 'bar',
      data: pairs(s.date, vals, i0, sign),
      itemStyle: { color },
      barMaxWidth: 6,
      barCategoryGap: '10%',
      stack: 'hl',
      large: true,
      emphasis: { disabled: true },
    })
    return {
      ...b,
      ...g,
      tooltip: {
        ...b.tooltip,
        valueFormatter: undefined,
        formatter: tipFmt([(v) => int(Math.abs(v)), (v) => int(Math.abs(v)), (v) => `${v > 0 ? '+' : ''}${(v * 100).toFixed(1)}%`], [3, 4]),
      },
      series: [
        bars('New highs', s.nh, 1, p.pos),
        bars('New lows', s.nl, -1, p.neg),
        ...signedAreas('Net % (highs − lows)', pairs(s.date, s.nhnl_pct, i0), p.pos, p.neg, 1),
      ],
    }
  }, [m, p, phone, range])
  const T = m.tiles.nhnl_pct
  const t = m.today
  const take =
    T.last !== null
      ? `${int(t.nh)} new highs vs ${int(t.nl)} new lows today: net ${T.last > 0 ? '+' : ''}${(T.last * 100).toFixed(1)}% of stocks, ${ord(T.pct_hist)} percentile since ${T.since.slice(0, 4)}.`
      : '—'
  return (
    <ChartCard
      pid="breadth_highs_lows"
      title="New 52-week highs − new lows"
      sub={take}
      range={[range, setRange]}
      option={option}
      height={[300, 340]}
      about={
        <>
          A new high (low) is a split-adjusted close at or above (at or below) the stock's highest (lowest) close of the past
          252 sessions, including today; a stock needs 252 sessions of history, so the series starts at the end of 2016. The
          lower panel is (highs − lows) / stocks with a full year of history. Wide swings around split dates are possible where
          the lake's adjustment is unconfirmed.
        </>
      }
    />
  )
}

function McClellanChart({ m }: { m: BreadthData }) {
  const p = usePalette()
  const phone = useIsPhone()
  const [range, setRange] = useRange('1Y')
  const option = useMemo(() => {
    const s = m.series
    const { i0 } = sliceOf(m, range)
    const g = twoGrids(p, phone, (v) => num(v, 0), (v) => num(v, 0), 'Oscillator', 'Summation index', '50%')
    const b = chartBase(p, phone, (v) => num(v, 1))
    return {
      ...b,
      ...g,
      tooltip: { ...b.tooltip, valueFormatter: undefined, formatter: tipFmt([(v) => num(v, 1), (v) => num(v, 1), (v) => num(v, 1), (v) => num(v, 0)], [1, 2]) },
      series: [
        ...signedAreas('Oscillator', pairs(s.date, s.osc, i0), p.pos, p.neg, 0),
        line('Summation', pairs(s.date, s.summation, i0), p.accent, {
          xAxisIndex: 1,
          yAxisIndex: 1,
          markLine: { silent: true, symbol: 'none', data: [{ yAxis: 0 }], lineStyle: { color: p.border, type: 'solid' }, label: { show: false } },
        }),
      ],
    }
  }, [m, p, phone, range])
  const o = m.tiles.osc
  const su = m.tiles.summation
  const take =
    o.last !== null && su.last !== null
      ? `Oscillator ${sgn(o.last, 1)} (${o.last >= 0 ? 'advances gaining momentum' : 'declines gaining momentum'}); summation index ${sgn(su.last, 0)}, ${ord(su.pct_hist)} percentile since ${su.since.slice(0, 4)} (${su.last >= 0 ? 'breadth trend positive' : 'breadth trend negative'}).`
      : '—'
  return (
    <ChartCard
      pid="breadth_mcclellan"
      title="McClellan oscillator and summation index"
      sub={take}
      range={[range, setRange]}
      option={option}
      height={[300, 340]}
      about={
        <>
          Ratio-adjusted net advances x = 1000 × (adv − dec) / (adv + dec) per session. Oscillator = EMA19(x) − EMA39(x), with
          smoothing 2/(N+1) = 10% and 5% (computed in SQL in closed form, starting from 0). Summation index = running sum of the
          oscillator (= 19·EMA39 − 9·EMA19, so its level doesn't depend on the start date). The first 100 sessions are blanked
          while the averages warm up. Above zero: advancing issues dominate.
        </>
      }
    />
  )
}

function UniverseChart({ m }: { m: BreadthData }) {
  const p = usePalette()
  const phone = useIsPhone()
  const option = useMemo(() => {
    const u = m.universe
    const b = chartBase(p, phone, (v) => int(v))
    const ax = timeAxes(p, phone, (v) => num(v, 0))
    return {
      ...b,
      grid: { ...b.grid, top: 16 },
      xAxis: ax.xAxis,
      yAxis: { ...ax.yAxis, scale: false, min: 0, ...axisStyle(p, phone), axisLabel: { color: p.faint, formatter: (v: number) => `${(v / 1000).toFixed(1)}k` } },
      series: [line('Qualifying stocks (weekly)', pairs(u.date, u.n, 0), p.faint, { areaStyle: { color: p.faint, opacity: 0.12 } })],
    }
  }, [m, p, phone])
  const u = m.universe.n
  const lo = Math.min(...u)
  const hi = Math.max(...u)
  return (
    <ChartCard
      pid="breadth_universe"
      title="Universe size"
      sub={`${int(u[0])} qualifying stocks in the first week of 2016, ${int(u[u.length - 1])} now (range ${int(lo)}–${int(hi)}). Shares, not counts, drive the panels above, so a change in coverage doesn't read as a change in breadth.`}
      option={option}
      height={[160, 180]}
      about={
        <>
          Stocks that qualified on the last session of each week. The lake's price history starts 2016-01-04 (Alpaca), so breadth
          can't go back to 2000: the 2000–2015 bear and bull markets are not in these percentiles.
        </>
      }
    />
  )
}
