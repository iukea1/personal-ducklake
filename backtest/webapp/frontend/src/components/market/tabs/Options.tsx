/* Market tab "Options" (#/market/options, GET /api/market/options, optlab/market_options.py): IV-rank breadth across
   optionable names (distribution today, history, key index/macro ETFs, weekly movers).
   New panels for this tab go in this file (and their data in optlab/market_options.py); see kit.tsx for the
   building blocks. */
import { useMemo, useState } from 'react'
import { int, num, pct, shortDate, signClass, spct } from '../../../lib/format'
import type { MarketData } from '../../../types'
import { axisStyle, EChart, useIsPhone, usePalette } from '../../EChart'
import { Banner, Card, cx, Segmented } from '../../ui'
import {
  AboutNote, type CboePc, CboePcPanel, chartBase, CoverageNote, ordPct, firstIndex, line, MiniStat, pairs, Panel, type RangeKey, RangeSel, rangeStart, type SeamSpan, SectionTitle, SortTable, sourceSeams,
  sourceColor, type SourceCoverage, type TabMeta, TabBody, timeAxes, tipFmt, useMarketTab, useRange,
} from '../kit'

/** a coverage row with its series' source key (for sourceSeams) */
type KeyedCoverage = SourceCoverage & { key?: string }

export interface OptionsData extends TabMeta {
  breadth: MarketData['breadth']
  putcall: {
    history: Record<'total' | 'equity' | 'index_etf' | 'total_10d' | 'equity_10d' | 'index_etf_10d', (number | null)[]> & { date: string[]; vol_total: number[] }
    stats: Record<string, { k: string; date: string; last: number; pct: number; med: number; min: number; max: number; n: number }>
  }
  unusual: {
    rows: UnusualRow[]
    date: string
    n_unusual: number
    n_active: number
    min_volume: number
    multiple: number
  }
  gex: {
    dates: { ticker: string; date: string; spot: number; net: number; calls: number; puts: number; contracts: number; oi: number; fb_share: number; fb_count_share: number }[]
    flip: { ticker: string; date: string; spot: number; flip: number | null; grid_spot: number[]; grid_net: number[] }[]
    strikes: Record<string, { strike: number[]; calls: (number | null)[]; puts: (number | null)[]; net: number[] }>
    min_contracts: number
  }
  /** SPX (quotes), OptionsDX 2010-2023: derived aggregates only */
  spx_quotes: {
    putcall: {
      history: { date: string[]; ratio: (number | null)[]; ratio_10d: (number | null)[]; vol: (number | null)[] }
      stats: { start: string; end: string; n: number; med: number; p10: number; p90: number; vol_2010: number; vol_2023: number }
    } | null
    spread: {
      history: { date: string[]; med: (number | null)[]; p25: (number | null)[]; p75: (number | null)[]; med_pts: (number | null)[]; n: (number | null)[] }
      stats: { start: string; end: string; months: number; first: number; last: number; worst: number; worst_date: string }
      dte: [number, number]
      delta: [number, number]
    } | null
    /** SPX put/call volume ratio per source (OptionsDX quotes 2010-2023, Cboe daily statistics, Cboe's SPX and
        all-index archives), each its own series with a session coverage note; Cboe stats on its newest session */
    putcall_sources?: {
      series: { key: string; label: string; start: string; end: string; sessions: number; has_oi: boolean; history: { date: string[]; ratio: (number | null)[]; ratio_10d: (number | null)[]; oi_ratio: (number | null)[] } }[]
      coverage: KeyedCoverage[]
      cboe: { date: string; last: number; last_10d: number; oi_last: number | null; med: number; p10: number; p90: number; vol_last: number; n: number } | null
      optionsdx_volume_share: { median: number; sessions: number } | null
    }
    /** the monthly median spread per source (OptionsDX SPX, DoltHub SPY, Alpaca SPX / SPY), each its own series */
    spread_sources?: {
      series: { key: string; label: string; start: string; end: string; months: number; history: { date: string[]; med: (number | null)[]; p25: (number | null)[]; p75: (number | null)[]; n: (number | null)[] } }[]
      coverage: KeyedCoverage[]
    }
  }
  /** newest options_eod snapshot per ticker (SPY, SPX): expiries nearest 30 and 45 DTE; {} before the first one */
  latest_quotes: Record<string, LatestExpiry[]>
  /** Cboe TOTAL / EQUITY / ETP / INDEX put/call, volume 2003- and open interest 2019-10- (optlab/market_cboe.py) */
  cboe_pc?: CboePc
}

interface LatestExpiry {
  target: number
  date: string
  expiration: string
  dte: number
  spot: number
  strikes: { strike: number[]; c_bid: (number | null)[]; c_ask: (number | null)[]; c_iv: (number | null)[]; p_bid: (number | null)[]; p_ask: (number | null)[]; p_iv: (number | null)[] }
}

interface UnusualRow {
  ticker: string
  vol: number
  avg20: number
  mult: number | null
  calls: number
  puts: number
  call_share: number
  r1d: number | null
  iv30: number | null
  iv_rank: number | null
  type: string | null
}

export default function Options() {
  const q = useMarketTab<OptionsData>('options')
  return (
    <TabBody q={q} skeleton={3}>
      {(m) => (
        <>
          <BreadthSection m={m} />
          <FlowSection m={m} />
          <GexSection m={m} />
          <SpxQuotesSection m={m} />
          <AboutNote>
            <p>
              IV rank breadth covers names with {m.breadth.min_obs}+ daily 30-day ATM IV readings in the past 365 days
              ({m.breadth.today?.n.toLocaleString() ?? '—'} names on {shortDate(m.breadth.today?.date)}); the history starts when that
              universe first reached 300 names. IV comes from option closes (Black-Scholes), not quoted vols. Lake snapshot{' '}
              {m.snapshot}, built in {m.seconds.toFixed(1)} s, cached 15 minutes.
            </p>
          </AboutNote>
        </>
      )}
    </TabBody>
  )
}

/* ------------------------------------------------------------------------------------- options breadth */

function BreadthSection({ m }: { m: OptionsData }) {
  const b = m.breadth
  const t = b.today
  return (
    <>
      <SectionTitle
        id="mk-breadth"
        title="Options market breadth"
        sub={`30-day ATM implied-vol rank (0 = the 1-year low, 100 = the 1-year high) across ${t?.n.toLocaleString() ?? '—'} optionable names with ${b.min_obs}+ IV readings in the past year (lake.iv_rank_daily, as of ${shortDate(t?.date)}).`}
      />
      <div className="grid gap-4 lg:grid-cols-5">
        <RankHistogram m={m} />
        <BreadthHistory m={m} />
      </div>
      <div className="grid gap-4 lg:grid-cols-5">
        <KeyIv m={m} />
        <Movers m={m} />
      </div>
    </>
  )
}

function RankHistogram({ m }: { m: OptionsData }) {
  const p = usePalette()
  const phone = useIsPhone()
  const b = m.breadth
  const t = b.today
  const option = useMemo(() => {
    const counts = Array.from({ length: 10 }, (_, i) => b.histogram.find((x) => x.bin === i)?.n ?? 0)
    const total = counts.reduce((a, c) => a + c, 0) || 1
    const col = (i: number) => (i <= 1 ? p.series[2] : i >= 8 ? p.series[1] : p.bench)
    return {
      ...chartBase(p, phone, (v) => `${v.toLocaleString()} names`),
      tooltip: {
        ...chartBase(p, phone, (v) => String(v)).tooltip,
        valueFormatter: undefined,
        formatter: (ps: { dataIndex: number; value: number }[]) => {
          const x = ps[0]
          return `IV rank ${x.dataIndex * 10}–${x.dataIndex * 10 + 10}<br/><b>${x.value.toLocaleString()}</b> names (${pct(x.value / total, 1)})`
        },
      },
      grid: { left: 8, right: 8, top: 16, bottom: 22, containLabel: true },
      xAxis: {
        type: 'category',
        data: counts.map((_, i) => `${i * 10}`),
        ...axisStyle(p, phone),
        splitLine: { show: false },
        axisLabel: { color: p.faint, interval: phone ? 1 : 0 },
        name: 'IV rank',
        nameLocation: 'middle',
        nameGap: 26,
        nameTextStyle: { color: p.faint },
      },
      yAxis: { type: 'value', ...axisStyle(p, phone), splitNumber: 3 },
      series: [
        {
          type: 'bar',
          data: counts.map((c, i) => ({ value: c, itemStyle: { color: col(i), borderRadius: [4, 4, 0, 0] } })),
          barCategoryGap: '12%',
        },
      ],
    }
  }, [b, p, phone])
  return (
    <Panel className="lg:col-span-2" pid="iv_rank_hist" title="IV rank distribution today" sub="Count of names per 10-point IV-rank bucket">
      <div className="grid grid-cols-3 gap-2 px-4">
        <MiniStat label="Rank ≥ 80" value={pct(t?.share_hi, 1)} dot={p.series[1]} />
        <MiniStat label="Median rank" value={t ? String(Math.round(t.median * 100)) : '—'} />
        <MiniStat label="Rank ≤ 20" value={pct(t?.share_lo, 1)} dot={p.series[2]} />
      </div>
      <div className="px-2 pb-3">
        <EChart option={option} height={phone ? 200 : 220} />
      </div>
    </Panel>
  )
}


function BreadthHistory({ m }: { m: OptionsData }) {
  const p = usePalette()
  const phone = useIsPhone()
  const [range, setRange] = useRange('1Y')
  const option = useMemo(() => {
    const h = m.breadth.history
    const start = rangeStart(m.as_of, range)
    const i0 = firstIndex(h.date, start)
    const ax = timeAxes(p, phone, (v) => `${Math.round(v * 100)}%`)
    return {
      ...chartBase(p, phone, (v) => pct(v, 1)),
      ...ax,
      yAxis: { ...ax.yAxis, scale: false, min: 0 },
      series: [
        line('Median IV rank', pairs(h.date, h.median, i0), p.accent, { lineStyle: { width: 2, color: p.accent } }),
        line('Share with rank ≥ 80', pairs(h.date, h.share_hi, i0), p.series[1]),
        line('Share with rank ≤ 20', pairs(h.date, h.share_lo, i0), p.series[2]),
      ],
    }
  }, [m, p, phone, range])
  return (
    <Panel
      className="lg:col-span-3"
      pid="iv_rank_breadth"
      title="How stressed is the whole options market?"
      sub={`Median IV rank and the share of names near their 1-year IV high or low, per session since ${shortDate(m.breadth.history.date[0])}`}
      right={<RangeSel value={range} onChange={setRange} options={['3M', '1Y', 'Max']} />}
    >
      <div className="px-2 pb-3">
        <EChart option={option} height={phone ? 250 : 286} />
      </div>
    </Panel>
  )
}

function RankBar({ v }: { v: number | null }) {
  if (v === null || v === undefined) return <span className="text-faint">—</span>
  return (
    <div className="flex items-center gap-2">
      <div className="h-1.5 w-12 shrink-0 overflow-hidden rounded-full bg-raised sm:w-16">
        <div className={cx('h-full rounded-full', v >= 0.8 ? 'bg-warn' : v <= 0.2 ? 'bg-accent' : 'bg-line-strong')} style={{ width: `${Math.max(3, v * 100)}%` }} />
      </div>
      <span className="w-6 text-right tabular-nums">{Math.round(v * 100)}</span>
    </div>
  )
}

function KeyIv({ m }: { m: OptionsData }) {
  return (
    <Panel className="lg:col-span-2" pid="iv_key_etfs" title="Index & macro ETFs" sub="30-day ATM IV, its 1-year rank and the change in IV over 5 sessions">
      <div className="px-4 pb-4">
        <table className="w-full text-[13px]">
          <thead>
            <tr className="border-b border-line text-xs text-faint">
              <th className="py-1.5 text-left font-medium">Ticker</th>
              <th className="py-1.5 text-right font-medium">IV30</th>
              <th className="py-1.5 pl-3 text-left font-medium">IV rank</th>
              <th className="py-1.5 text-right font-medium">1W Δ IV</th>
            </tr>
          </thead>
          <tbody>
            {m.breadth.key.map((r) => (
              <tr key={r.ticker} className="border-b border-line/60 last:border-0">
                <td className="py-1.5 font-semibold text-fg">{r.ticker}</td>
                <td className="py-1.5 text-right text-fg tabular-nums">{pct(r.iv30, 1)}</td>
                <td className="py-1.5 pl-3 text-muted">
                  <RankBar v={r.rank} />
                </td>
                <td className={cx('py-1.5 text-right tabular-nums', signClass(r.d_iv30_1w === null ? null : -r.d_iv30_1w))}>
                  {r.d_iv30_1w === null ? '—' : `${r.d_iv30_1w >= 0 ? '+' : ''}${(r.d_iv30_1w * 100).toFixed(1)}`}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        <div className="mt-2 text-[11px] text-faint">1W Δ IV in vol points; red = implied vol rose.</div>
      </div>
    </Panel>
  )
}

function Movers({ m }: { m: OptionsData }) {
  const up = m.breadth.movers.filter((x) => x.side === 'up')
  const down = m.breadth.movers.filter((x) => x.side === 'down')
  const List = ({ rows, title }: { rows: typeof up; title: string }) => (
    <div className="min-w-0">
      <div className="mb-1 text-[11px] font-medium tracking-wide text-faint uppercase">{title}</div>
      <table className="w-full text-[13px]">
        <thead>
          <tr className="border-b border-line text-xs text-faint">
            <th className="py-1 text-left font-medium">Ticker</th>
            <th className="py-1 pl-2 text-left font-medium">Rank now</th>
            <th className="py-1 text-right font-medium">Δ rank</th>
            <th className="py-1 text-right font-medium">Δ IV</th>
            <th className="hidden py-1 text-right font-medium sm:table-cell">Δ price</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.ticker} className="border-b border-line/60 last:border-0">
              <td className="py-1.5 font-semibold text-fg">{r.ticker}</td>
              <td className="py-1.5 pl-2 text-muted">
                <RankBar v={r.rank} />
              </td>
              <td className="py-1.5 text-right text-fg tabular-nums">
                {r.d_rank >= 0 ? '+' : ''}
                {Math.round(r.d_rank * 100)}
              </td>
              <td className="py-1.5 text-right text-muted tabular-nums">
                {r.d_iv30 >= 0 ? '+' : ''}
                {(r.d_iv30 * 100).toFixed(1)}
              </td>
              <td className={cx('hidden py-1.5 text-right tabular-nums sm:table-cell', signClass(r.d_spot))}>{spct(r.d_spot, 1)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
  return (
    <Panel
      className="lg:col-span-3"
      pid="iv_rank_movers"
      title="Biggest IV-rank moves this week"
      sub="Change in IV rank over 5 sessions; names with a price of at least $5 in the breadth universe. Δ IV in vol points."
    >
      <div className="grid gap-5 px-4 pb-4 md:grid-cols-2">
        <List rows={up} title="IV rank rising" />
        <List rows={down} title="IV rank falling" />
      </div>
    </Panel>
  )
}

/* ------------------------------------------------------------------------------------- option flow */

/** 0.84 -> "84th" */
function ord(x: number | null | undefined) {
  if (typeof x !== 'number' || !Number.isFinite(x)) return '—'
  const n = Math.round(x * 100)
  const t = n % 100
  const suf = t >= 11 && t <= 13 ? 'th' : ['th', 'st', 'nd', 'rd'][n % 10] ?? 'th'
  return `${n}${suf}`
}

/** $1.2bn / $350M */
function bn(x: number | null | undefined) {
  if (typeof x !== 'number' || !Number.isFinite(x)) return '—'
  const a = Math.abs(x)
  const sg = x < 0 ? '−' : '+'
  return a >= 1e9 ? `${sg}$${num(a / 1e9, 1)}bn` : `${sg}$${num(a / 1e6, 0)}M`
}

type PcKey = 'total' | 'equity' | 'index_etf'
const PC: Record<PcKey, { label: string; short: string }> = {
  total: { label: 'All stock + ETF options', short: 'Total' },
  equity: { label: 'Single stocks only', short: 'Stocks' },
  index_etf: { label: 'SPY + QQQ', short: 'SPY+QQQ' },
}

function FlowSection({ m }: { m: OptionsData }) {
  return (
    <>
      <SectionTitle
        id="mk-flow"
        title="Option flow"
        sub={`Daily put and call contract volume from every option bar in the lake since Feb 2024 (${int(m.putcall.history.vol_total[m.putcall.history.vol_total.length - 1])} contracts on ${shortDate(m.putcall.history.date[m.putcall.history.date.length - 1])}).`}
      />
      <PutCall m={m} />
      <CboeFlow m={m} />
      <Unusual m={m} />
    </>
  )
}

function pcTakeaway(m: OptionsData) {
  const e = m.putcall.stats.equity_10d
  const x = m.putcall.stats.index_etf_10d
  if (!e) return 'No data'
  const mood =
    e.pct >= 0.8 ? 'Stock-option traders are buying puts more than usual (defensive).' : e.pct <= 0.2 ? 'Stock-option traders lean to calls more than usual (risk-on, sometimes froth).' : 'Single-stock put/call is in its normal range.'
  return `${mood} 10-day stock P/C ${num(e.last, 2)} (${ord(e.pct)} pct)${x ? `; SPY+QQQ ${num(x.last, 2)} (${ord(x.pct)} pct), where puts are mostly hedges` : ''}.`
}

function PutCall({ m }: { m: OptionsData }) {
  const p = usePalette()
  const phone = useIsPhone()
  const [range, setRange] = useRange('1Y')
  const [k, setK] = useState<PcKey>('equity')
  const h = m.putcall.history
  const option = useMemo(() => {
    const i0 = firstIndex(h.date, rangeStart(m.as_of, range))
    const st = m.putcall.stats[`${k}_10d`]
    const b = chartBase(p, phone, (v) => num(v, 2))
    return {
      ...b,
      ...timeAxes(p, phone, (v) => num(v, 1)),
      series: [
        line('Daily', pairs(h.date, h[k], i0), p.faint, { lineStyle: { width: 1, color: p.faint, opacity: 0.7 } }),
        line('10-day average', pairs(h.date, h[`${k}_10d`], i0), p.accent, {
          lineStyle: { width: 2.2, color: p.accent },
          markLine: st
            ? { silent: true, symbol: 'none', lineStyle: { color: p.faint, type: [3, 3], width: 1 }, label: { color: p.faint, fontSize: 10, position: 'insideEndTop', formatter: `median ${num(st.med, 2)}` }, data: [{ yAxis: st.med }] }
            : undefined,
        }),
      ],
    }
  }, [h, k, m, p, phone, range])
  return (
    <Panel
      pid="lake_putcall"
      title="Put/call volume ratio"
      sub={pcTakeaway(m)}
      right={
        <div className="flex flex-wrap items-center gap-2">
          <div className="w-60">
            <Segmented<PcKey> label="Universe" size="sm" value={k} onChange={setK} options={(Object.keys(PC) as PcKey[]).map((x) => ({ value: x, label: PC[x].short }))} />
          </div>
          <RangeSel value={range} onChange={setRange} options={['3M', '1Y', 'Max'] as RangeKey[]} />
        </div>
      }
      about={
        <>
          <p>
            Put volume ÷ call volume per session, summed over lake.silver.option_bars (lake.option_volume_daily, per session and ticker; a bar counts toward
            the first session on or after its date). Universes: <b>Total</b> = every stock and ETF option; <b>Stocks</b> = underlyings
            whose security_master quote_type is EQUITY; <b>SPY+QQQ</b> = the two index ETFs. Cash-settled index options (SPX, XSP, VIX, NDX,
            RUT…) are left out of all three: the lake’s SPX/SPXW chains are only complete from 2026 (SPXW from May 2026), so including them
            would shift the level mid-history. Adjusted contracts (roots like APO1) are dropped.
          </p>
          <p>
            10-day average = mean of the last 10 daily ratios. Percentile = share of sessions since Feb 2024 ({m.putcall.stats.total?.n ?? '—'}) at or
            below today. Volume is contracts, not premium or delta; a large paired trade moves a single day.
          </p>
        </>
      }
    >
      <div className="grid grid-cols-3 gap-2 px-4">
        {(Object.keys(PC) as PcKey[]).map((x) => {
          const d = m.putcall.stats[x]
          const t = m.putcall.stats[`${x}_10d`]
          return (
            <MiniStat
              key={x}
              label={PC[x].short}
              value={num(t?.last, 2)}
              dot={x === k ? p.accent : undefined}
              sub={`10d · ${ord(t?.pct)} pct · today ${num(d?.last, 2)}`}
            />
          )
        })}
      </div>
      <div className="px-2 pb-3">
        <EChart option={option} height={phone ? 240 : 280} />
      </div>
    </Panel>
  )
}

/** One colour per Cboe product on this tab. */
function cboeColor(p: ReturnType<typeof usePalette>, k: string) {
  return ({ TOTAL: p.series[1], EQUITY: p.accent, ETP: p.series[2], INDEX: p.series[0] } as Record<string, string>)[k] ?? p.series[4]
}

function CboeFlow({ m }: { m: OptionsData }) {
  const p = usePalette()
  const c = m.cboe_pc
  if (!c?.products.length) return null
  const col = (k: string) => cboeColor(p, k)
  const eq = c.products.find((x) => x.key === 'EQUITY')
  const lake = m.putcall.stats.equity_10d
  return (
    <div className="grid gap-4">
      <CboePcPanel
        pid="cboe_putcall"
        data={c}
        title="Put/call volume ratio, all U.S. exchanges (Cboe, 2003–)"
        initialRange="5Y"
        colors={col}
        sub={(x) =>
          `${x.label}: 10-day ${x.stats.last_10d?.toFixed(2) ?? '—'} on ${shortDate(x.stats.date)}, ${ordPct(x.stats.pct_10d)} percentile since ${x.stats.since.slice(0, 4)} (${ordPct(x.stats.pct_10d_5y)} over 5 years).${x.key === 'EQUITY' && lake ? ` The lake's own stock ratio above: ${num(lake.last, 2)} (${ordPct(lake.pct)} pct since Feb 2024).` : ''}`
        }
        about={
          <>
            <p>
              Cboe's published U.S. options statistics (lake.cboe_put_call_daily), each product its own series and none mixed into the lake's
              ratios above: <b>Total</b> every listed option; <b>Equity</b> single stocks; <b>ETP</b> ETF/ETN options (from 2006-11);{' '}
              <b>Index</b> cash-settled index options. Before {c.etp_split} Cboe counted ETP options inside equity and index volume. The
              lake's own ratios above sum OPRA trades from Alpaca since Feb 2024 and leave index options out; Cboe covers every exchange,
              so levels differ{eq && lake ? ` (equity 10-day: Cboe ${num(eq.stats.last_10d, 2)} vs lake ${num(lake.last, 2)})` : ''}.
            </p>
            <p>
              10-day average = the mean of the last 10 daily ratios; percentile = share of the product's sessions at or below today (full
              history and last 5 years). Personal research use only (Cboe's terms).
            </p>
          </>
        }
      />
      <CboePcPanel
        pid="cboe_putcall_oi"
        data={c}
        mode="oi"
        title="Put/call open-interest ratio (Cboe, 2019-10–)"
        initialRange="Max"
        colors={col}
        sub={() => {
          const t = c.products.find((x) => x.key === 'TOTAL')
          return t
            ? `Open puts per open call, all listed options: ${num(t.stats.oi_last, 2)} on ${shortDate(t.stats.date)}, the ${ordPct(t.stats.oi_pct)} percentile of ${t.stats.oi_n.toLocaleString()} sessions since ${shortDate(t.stats.oi_since)}. Open interest moves slowly: it shows the stock of hedges, volume the day's flow.`
            : undefined
        }}
        about={
          <p>
            put open interest ÷ call open interest per session and product, from Cboe's daily statistics (lake.cboe_put_call_daily; open
            interest is only in the daily JSON, {c.oi_start} on). Percentiles are over those sessions only. Open interest is the previous
            day's close as Cboe reports it.
          </p>
        }
      />
    </div>
  )
}

function Unusual({ m }: { m: OptionsData }) {
  const u = m.unusual
  const top = u.rows[0]
  return (
    <Panel
      pid="unusual_volume"
      title="Unusual option volume"
      sub={`${u.n_unusual} of ${u.n_active} underlyings with ${int(u.min_volume)}+ contracts traded at least ${u.multiple}× their 20-session average on ${shortDate(u.date)}${top ? `; the biggest jump: ${top.ticker} at ${num(top.mult, 0)}× (${pct(top.call_share, 0)} calls)` : ''}. Top 20 by multiple.`}
      about={
        <p>
          Total option volume (all expiries and strikes) on the newest session vs the mean of the previous 20 sessions (a session with no
          bars counts as 0); index options are excluded. Day move = split-adjusted close vs the previous close (lake.prices_adjusted); IV
          rank = lake.iv_rank_daily (blank when the name has too few IV readings). Volume alone doesn’t tell buyer from seller or
          opening from closing; a large multiple on a quiet name is often one block or a spread (equal calls and puts).
        </p>
      }
    >
      <div className="px-4 pb-2">
        <SortTable<UnusualRow>
          rows={u.rows}
          rowKey={(r) => r.ticker}
          initialSort="mult"
          minWidth={340}
          cols={[
            { key: 'ticker', label: 'Ticker', align: 'left', render: (r) => <span className="font-semibold">{r.ticker}</span> },
            { key: 'vol', label: 'Volume', render: (r) => int(r.vol) },
            { key: 'mult', label: '× avg', render: (r) => (r.mult === null ? 'new' : `${num(r.mult, 1)}×`), title: 'today ÷ 20-session average' },
            { key: 'avg20', label: '20d avg', render: (r) => int(r.avg20), wide: true },
            { key: 'call_share', label: 'Calls', render: (r) => pct(r.call_share, 0), title: 'call share of the volume' },
            { key: 'puts', label: 'Puts', render: (r) => int(r.puts), wide: true },
            { key: 'r1d', label: 'Stock 1D', render: (r) => spct(r.r1d, 1), cellClass: (r) => signClass(r.r1d) || 'text-fg' },
            { key: 'iv_rank', label: 'IV rank', render: (r) => (r.iv_rank === null ? '—' : String(Math.round(r.iv_rank * 100))), wide: true },
          ]}
        />
      </div>
    </Panel>
  )
}

/* ------------------------------------------------------------------------------------- dealer gamma */

function GexSection({ m }: { m: OptionsData }) {
  const g = m.gex
  const tickers = ['SPY', 'QQQ', 'SPX'].filter((t) => g.strikes[t])
  const [tk, setTk] = useState(tickers[0] ?? 'SPY')
  const dates = [...new Set(g.dates.map((d) => d.date))].sort()
  return (
    <>
      <SectionTitle
        id="mk-gex"
        title="Dealer gamma exposure (estimate)"
        sub={`From open interest: ${dates.length} date${dates.length === 1 ? '' : 's'} with full chains so far (${dates.map(shortDate).join(', ') || 'none'}). The morning job records one more each weekday, so this history grows daily.`}
      />
      <Banner tone="info">
        Assumption, not fact: dealers are taken to be long every call and short every put (customers sell calls and buy puts). Real
        positioning is unknown, so the sign and the flip level are only as good as that assumption.
      </Banner>
      {tickers.length ? <GexPanel m={m} tk={tk} setTk={setTk} tickers={tickers} /> : <Card className="p-4 text-sm text-muted">No open-interest date has a full chain yet.</Card>}
    </>
  )
}

function GexPanel({ m, tk, setTk, tickers }: { m: OptionsData; tk: string; setTk: (t: string) => void; tickers: string[] }) {
  const p = usePalette()
  const phone = useIsPhone()
  const g = m.gex
  const last = g.dates.filter((d) => d.ticker === tk).sort((a, b) => (a.date < b.date ? 1 : -1))[0]
  const fl = g.flip.find((f) => f.ticker === tk)
  const st = g.strikes[tk]
  const flipPct = fl?.flip && last ? fl.flip / last.spot - 1 : null
  const strikeOpt = useMemo(() => {
    const b = chartBase(p, phone, (v) => bn(v))
    const marks: { xAxis: number; name: string; label?: object }[] = []
    if (last) marks.push({ xAxis: last.spot, name: `spot ${num(last.spot, 0)}`, label: { position: 'start' } })
    if (fl?.flip) marks.push({ xAxis: fl.flip, name: `flip ${num(fl.flip, 0)}` })
    return {
      ...b,
      tooltip: { ...b.tooltip, trigger: 'axis', valueFormatter: undefined, formatter: tipFmt([bn, bn, bn]) },
      legend: { ...(b as { legend?: object }).legend, top: 0 },
      grid: { left: 8, right: phone ? 8 : 16, top: 32, bottom: 8, containLabel: true },
      xAxis: { type: 'value', scale: true, ...axisStyle(p, phone), splitLine: { show: false }, axisLabel: { color: p.faint, formatter: (v: number) => num(v, 0) } },
      yAxis: { type: 'value', ...axisStyle(p, phone), axisLabel: { color: p.faint, formatter: (v: number) => `${num(v / 1e9, 1)}` }, name: '$bn per 1% move', nameTextStyle: { color: p.faint, align: 'left' } },
      series: [
        { name: 'Calls (+)', type: 'bar', stack: 'g', barMaxWidth: 6, data: st.strike.map((x, i) => [x, st.calls[i] ?? 0]), itemStyle: { color: p.pos, opacity: 0.75 } },
        { name: 'Puts (−)', type: 'bar', stack: 'g', barMaxWidth: 6, data: st.strike.map((x, i) => [x, st.puts[i] ?? 0]), itemStyle: { color: p.neg, opacity: 0.75 } },
        line('Net', st.strike.map((x, i) => [x, st.net[i]]), p.text, {
          lineStyle: { width: 1.2, color: p.text },
          markLine: { silent: true, symbol: 'none', lineStyle: { color: p.warn, type: [4, 3], width: 1 }, label: { color: p.faint, fontSize: 10, formatter: (x: { name: string }) => x.name }, data: marks },
        }),
      ],
    }
  }, [st, last, fl, p, phone])
  const profOpt = useMemo(() => {
    const b = chartBase(p, phone, (v) => bn(v))
    const data = fl ? fl.grid_spot.map((x, i) => [x, fl.grid_net[i]]).filter(([x]) => Math.abs(x / fl.spot - 1) <= 0.1 + 1e-9) : []
    return {
      ...b,
      grid: { left: 8, right: phone ? 8 : 16, top: 24, bottom: 8, containLabel: true },
      xAxis: { type: 'value', min: data.length ? data[0][0] : undefined, max: data.length ? data[data.length - 1][0] : undefined, ...axisStyle(p, phone), splitLine: { show: false }, axisLabel: { color: p.faint, hideOverlap: true, formatter: (v: number) => num(v, 0) } },
      yAxis: { type: 'value', ...axisStyle(p, phone), axisLabel: { color: p.faint, formatter: (v: number) => `${num(v / 1e9, 0)}` }, name: '$bn', nameTextStyle: { color: p.faint, align: 'left' } },
      series: [
        line('Total GEX if spot were here', data, p.accent, {
          areaStyle: { color: p.accentSoft },
          markLine: {
            silent: true, symbol: 'none', lineStyle: { color: p.warn, type: [4, 3], width: 1 }, label: { color: p.faint, fontSize: 10, formatter: (x: { name: string }) => x.name },
            data: [{ yAxis: 0, name: '' }, ...(last ? [{ xAxis: last.spot, name: 'spot' }] : []), ...(fl?.flip ? [{ xAxis: fl.flip, name: 'flip' }] : [])],
          },
        }),
      ],
    }
  }, [fl, last, p, phone])
  const take = last
    ? last.net < 0
      ? `Estimated dealer gamma is negative (${bn(last.net)} per 1% move): hedging would add to moves, so swings can extend.${flipPct !== null ? ` It turns positive about ${pct(Math.abs(flipPct), 1)} ${flipPct > 0 ? 'above' : 'below'} spot (${num(fl?.flip, 0)}).` : ''}`
      : `Estimated dealer gamma is positive (${bn(last.net)} per 1% move): hedging would damp moves.${flipPct !== null ? ` It turns negative about ${pct(Math.abs(flipPct), 1)} ${flipPct > 0 ? 'above' : 'below'} spot (${num(fl?.flip, 0)}).` : ''}`
    : 'No data'
  return (
    <Panel
      pid="gex"
      title={`${tk} gamma by strike on ${shortDate(last?.date)}`}
      sub={take}
      right={
        <div className="w-48">
          <Segmented<string> label="Underlying" size="sm" value={tk} onChange={setTk} options={tickers.map((t) => ({ value: t, label: t }))} />
        </div>
      }
      about={
        <>
          <p>
            Per contract: Black-Scholes gamma × open interest × 100 × spot² × 1% = dollars of delta dealers would trade for a 1% move. Open
            interest from lake.silver.option_contract_observations (the latest observation per contract and date); only dates where an
            underlying has {int(g.min_contracts)}+ contracts with OI count. Spot = that date’s close (SPY/QQQ from prices_adjusted, SPX from
            index_prices); r = Treasury curve at each expiry; q = trailing dividend yield (SPY’s for SPX).
          </p>
          <p>
            IV: solved from the contract’s own close when it traded that day (volume ≥ 1, close ≥ $0.05), else the underlying’s 30-day ATM IV
            (lake.iv_daily) as a fallback. Fallback contracts: {pct(last?.fb_count_share, 0)} of contracts, {pct(last?.fb_share, 1)} of gross
            gamma. The flip re-prices every gamma at spots from 85% to 115% (IVs held fixed) and takes the − to + crossing nearest spot.
          </p>
          <p>
            Caveats: the OI snapshot is taken after the fact, so contracts that expired between the OI date and the snapshot (e.g. Friday
            weeklies) are missing. Strike chart shows ±12% around spot.
          </p>
        </>
      }
    >
      {last && (
        <div className="grid grid-cols-2 gap-2 px-4 sm:grid-cols-4">
          <MiniStat label="Net GEX" value={bn(last.net)} sub="per 1% move" dot={last.net < 0 ? p.neg : p.pos} />
          <MiniStat label="Calls / puts" value={`${num(last.calls / 1e9, 1)} / ${num(last.puts / 1e9, 1)}`} sub="$bn" />
          <MiniStat label="Spot" value={num(last.spot, 2)} sub={`${int(last.contracts)} contracts`} />
          <MiniStat label="Zero-gamma flip" value={fl?.flip ? num(fl.flip, 0) : 'none in ±15%'} sub={flipPct !== null ? `${spct(flipPct, 1)} vs spot` : undefined} />
        </div>
      )}
      <div className="grid gap-2 px-2 pb-3 lg:grid-cols-3">
        <div className="min-w-0 lg:col-span-2">
          <EChart option={strikeOpt} height={phone ? 260 : 300} />
        </div>
        <div className="min-w-0">
          <div className="px-2 pt-2 text-xs text-muted">Total if spot moved ±10% (IVs fixed)</div>
          <EChart option={profOpt} height={phone ? 200 : 276} />
        </div>
      </div>
      {g.dates.length > 0 && (
        <div className="px-4 pb-2">
          <div className="mb-1 text-[11px] font-medium tracking-wide text-faint uppercase">Net GEX by OI date</div>
          <SortTable
            rows={g.dates}
            rowKey={(r) => `${r.ticker}-${r.date}`}
            initialSort="date"
            cols={[
              { key: 'date', label: 'Date', align: 'left', render: (r) => shortDate(r.date) },
              { key: 'ticker', label: 'Ticker', align: 'left' },
              { key: 'net', label: 'Net', render: (r) => bn(r.net), cellClass: (r) => signClass(r.net) || 'text-fg' },
              { key: 'calls', label: 'Calls', render: (r) => bn(r.calls), wide: true },
              { key: 'puts', label: 'Puts', render: (r) => bn(r.puts), wide: true },
              { key: 'oi', label: 'OI', render: (r) => int(r.oi) },
            ]}
          />
        </div>
      )}
    </Panel>
  )
}

/* ------------------------------------------------------------------------------------- SPX (quotes) and latest quotes */

const yr = (d: string | undefined) => (d ? d.slice(0, 4) : '—')

function SpxQuotesSection({ m }: { m: OptionsData }) {
  const x = m.spx_quotes
  return (
    <>
      <SectionTitle
        id="mk-spx-quotes"
        title="SPX and SPY quotes: history and today"
        sub="SPX put/call volume from Cboe's daily market statistics and its archives, and from OptionsDX SPX end-of-day quotes (2010–2023); bid/ask spreads from OptionsDX, DoltHub SPY quotes and Alpaca snapshots as separate series (derived aggregates only); and the newest SPY/SPX chain snapshot."
      />
      {x.putcall || x.putcall_sources?.series.length || x.spread ? (
        <div className="grid gap-4 lg:grid-cols-2">
          {(x.putcall || x.putcall_sources?.series.length) && <SpxPutCall m={m} />}
          {x.spread && <SpxSpread m={m} />}
        </div>
      ) : (
        <Card className="px-4 py-3 text-sm text-muted">No SPX quote history in the lake (lake.optionsdx_spx_quotes is empty).</Card>
      )}
      <LatestQuotes m={m} />
    </>
  )
}

/** One fixed colour per put/call source on this panel (the Cboe archive shares its daily series' colour, dashed). */
function pcColor(p: ReturnType<typeof usePalette>, key: string) {
  if (key === 'optionsdx') return sourceColor(p, 'optionsdx')
  if (key === 'cboe_index') return p.series[5]
  return p.series[0]
}

/** Short legend names (the lines are 10-day ratios unless named daily; the About note says so). */
const PC_LEGEND: Record<string, string> = {
  optionsdx: 'OptionsDX SPX quotes', cboe_spx: 'SPX+SPXW (Cboe)', cboe_spx_archive: 'SPX (Cboe archive)', cboe_index: 'All index options (Cboe)',
}

/** The SPX put/call lineage for sourceSeams: OptionsDX quotes, Cboe's spxpc archive, then Cboe's daily statistics.
    'All index options' is another product over the whole span (its own ETP split is on the Cboe panel), so no seam. */
function pcSpans(m: OptionsData): SeamSpan[] {
  return (m.spx_quotes.putcall_sources?.coverage ?? [])
    .filter((c) => c.key && c.key !== 'cboe_index')
    .map((c) => ({ key: c.key!, label: PC_LEGEND[c.key!] ?? c.label, start: c.start, end: c.end }))
}

/** Move a shaded span's label to the bottom when it starts within a year of the previous span's (OptionsDX 2010-01
    and the Cboe archive 2010-07 would print on top of each other). */
function staggerLabels<T extends { markArea?: unknown }>(seams: T): T {
  type Area = [{ xAxis: string; label?: { position?: string } }, unknown]
  const data = (seams.markArea as { data?: Area[] } | undefined)?.data
  data?.forEach((a, i) => {
    if (i && a[0].label && Date.parse(a[0].xAxis) - Date.parse(data[i - 1][0].xAxis) < 365 * 864e5 && data[i - 1][0].label?.position !== 'insideBottomLeft') {
      a[0].label = { ...a[0].label, position: 'insideBottomLeft' }
    }
  })
  return seams
}

function SpxPutCall({ m }: { m: OptionsData }) {
  const p = usePalette()
  const phone = useIsPhone()
  const src = m.spx_quotes.putcall_sources
  const dx = m.spx_quotes.putcall
  const cb = src?.cboe ?? null
  const share = src?.optionsdx_volume_share ?? null
  const series = useMemo(() => {
    // fallback for an older API payload: the OptionsDX series alone
    if (!src?.series.length && dx) return [{ key: 'optionsdx', label: 'SPX quotes (OptionsDX)', start: dx.stats.start, end: dx.stats.end, sessions: dx.stats.n, has_oi: false, history: { ...dx.history, oi_ratio: [] } }]
    return src?.series ?? []
  }, [src, dx])
  const option = useMemo(() => {
    const b = chartBase(p, phone, (v) => num(v, 2))
    const out: unknown[] = []
    const seams = staggerLabels(sourceSeams(pcSpans(m), null, p, (k) => pcColor(p, k)))
    for (const x of series) {
      const c = pcColor(p, x.key)
      const h = x.history
      const name = PC_LEGEND[x.key] ?? x.label
      if (x.key === 'cboe_spx') {
        out.push(line(`${name} daily`, pairs(h.date, h.ratio, 0), c, { lineStyle: { width: 1, color: c, opacity: 0.35 } }))
      }
      out.push(line(name, pairs(h.date, h.ratio_10d, 0), c, {
        lineStyle: { width: x.key === 'cboe_spx' ? 2 : 1.6, color: c, ...(x.key === 'cboe_spx_archive' ? { type: [5, 3] } : {}) },
        showSymbol: x.sessions < 4,
      }))
      if (x.key === 'cboe_spx' && x.has_oi) {
        out.push(line('SPX+SPXW open interest (Cboe)', pairs(h.date, h.oi_ratio, 0), c, { lineStyle: { width: 1.2, color: c, type: [2, 3] } }))
      }
    }
    if (out.length) out[0] = { ...(out[0] as object), ...seams }
    // the legend wraps to 2-3 rows: keep the plot below it
    return { ...b, grid: { ...b.grid, top: phone ? 84 : 56 }, ...timeAxes(p, phone, (v) => num(v, 1)), series: out }
  }, [series, m, p, phone])
  const starts = series.map((x) => x.start).filter(Boolean).sort()
  const ends = series.map((x) => x.end).filter(Boolean).sort()
  const sub = cb
    ? `Cboe, ${shortDate(cb.date)}: ${num(cb.last, 2)} puts per call in SPX + SPXW (10-day ${num(cb.last_10d, 2)}; median ${num(cb.med, 2)} since ${yr(series.find((x) => x.key === 'cboe_spx')?.start)}, 10th–90th pct ${num(cb.p10, 2)}–${num(cb.p90, 2)})${cb.oi_last != null ? `; open interest ${num(cb.oi_last, 2)} puts per call` : ''}. Index options are mostly hedges, so this runs well above the stock ratios above.`
    : dx
      ? `OptionsDX SPX quotes: median ${num(dx.stats.med, 2)} puts per call (10th–90th pct ${num(dx.stats.p10, 2)}–${num(dx.stats.p90, 2)}). Index options are mostly hedges, so this runs well above the stock ratios above.`
      : 'No SPX put/call history yet.'
  return (
    <Panel
      pid="spx_putcall_sources"
      title={`SPX put/call volume ratio, ${yr(starts[0])}–${yr(ends[ends.length - 1])}`}
      sub={sub}
      about={
        <p>
          Put volume ÷ call volume per session, each source its own line; every line is the 10-day ratio (total put ÷ total call volume
          over the last 10 sessions) except the faint daily SPX+SPXW line and the dotted open-interest line.
          {' '}<b>SPX + SPXW (Cboe)</b>: Cboe’s daily U.S. options market statistics (lake.cboe_put_call_daily, product SPX = SPX + SPXW, + SPXO since 2026),
          volume across all exchanges, with the open-interest put/call ratio as a dotted line; refreshed each weekday morning.
          {' '}<b>SPX (Cboe archive)</b>: Cboe’s spxpc.csv, 2010–2019, the same product family at the same volume level, dashed.
          {' '}<b>All index options (Cboe)</b>: every cash-settled index option (SPX, VIX, XSP, …; before 2012-06-11 also ETP options), from Cboe’s
          archives back to 2003 and the daily statistics after 2019-10. <b>SPX quotes (OptionsDX)</b>: put ÷ call volume over every SPX and SPXW
          strike and expiry in lake.optionsdx_spx_quotes, 2010–2023
          {share ? ` (the vendor’s volume is a median ${pct(share.median, 0)} of Cboe’s on the ${share.sessions.toLocaleString()} sessions both have, so its level differs)` : ''}.
          {' '}None is mixed into the lake’s ratios above, which leave index options out and start in Feb 2024. Cboe’s statistics are for personal
          research only (its terms): shown as a chart, never as a download.
        </p>
      }
    >
      <div className="px-2 pb-1">
        <EChart option={option} height={phone ? 260 : 300} />
      </div>
      <CoverageNote items={src?.coverage ?? []} />
    </Panel>
  )
}

/** Monthly coverage rows ('2019-05') to day spans: the first of the start month to the last of the end month. */
function spreadSpans(m: OptionsData): SeamSpan[] {
  const eom = (ym: string) => new Date(Date.UTC(Number(ym.slice(0, 4)), Number(ym.slice(5, 7)), 0)).toISOString().slice(0, 10)
  return (m.spx_quotes.spread_sources?.coverage ?? [])
    .filter((c) => c.key)
    .map((c) => ({ key: c.key!, label: c.label, start: `${c.start.slice(0, 7)}-01`, end: eom(c.end) }))
}

function SpxSpread({ m }: { m: OptionsData }) {
  const p = usePalette()
  const phone = useIsPhone()
  const { history: h, stats: st, dte, delta } = m.spx_quotes.spread!
  const others = useMemo(() => (m.spx_quotes.spread_sources?.series ?? []).filter((x) => x.key !== 'optionsdx'), [m.spx_quotes.spread_sources])
  const option = useMemo(() => {
    const b = chartBase(p, phone, (v) => pct(v, 1))
    return {
      ...b,
      ...timeAxes(p, phone, (v) => pct(v, 0)),
      series: [
        line('SPX quotes (OptionsDX), median', pairs(h.date, h.med, 0), sourceColor(p, 'optionsdx'), { lineStyle: { width: 2, color: sourceColor(p, 'optionsdx') }, showSymbol: false, ...sourceSeams(spreadSpans(m), null, p) }),
        line('OptionsDX 25th pct', pairs(h.date, h.p25, 0), p.faint, { lineStyle: { width: 1, color: p.faint, type: [3, 3] } }),
        line('OptionsDX 75th pct', pairs(h.date, h.p75, 0), p.faint, { lineStyle: { width: 1, color: p.faint, type: [3, 3] } }),
        ...others.map((x) => {
          const c = sourceColor(p, x.key)
          return line(`${x.label}, median`, pairs(x.history.date, x.history.med, 0), c, { lineStyle: { width: 1.6, color: c }, showSymbol: x.months < 4 })
        }),
      ],
    }
  }, [h, others, m, p, phone])
  return (
    <Panel
      pid="spx_spread_sources"
      title={`SPX/SPY bid/ask spread by source, ${yr(st.start)}–`}
      sub={`Median spread as a share of the mid for ~45-day ${Math.round(delta[0] * 100)}–${Math.round(delta[1] * 100)}Δ puts: ${pct(st.first, 1)} in ${st.start?.slice(0, 7)}, ${pct(st.last, 1)} in ${st.end?.slice(0, 7)} (widest ${pct(st.worst, 1)}, ${st.worst_date?.slice(0, 7)}). What selling at the bid instead of the mid costs.`}
      about={
        <p>
          Per month, every SPX/SPXW put in lake.optionsdx_spx_quotes {dte[0]}–{dte[1]} days to expiry with vendor |delta| {delta[0]}–{delta[1]}
          {' '}and a bid: (ask − bid) ÷ mid at the 16:00 snapshot, median and 25th/75th percentiles across those quotes ({st.months} months).
          No-bid quotes (bid = 0) are left out. Half the spread is the cost of selling at the bid vs the mid. The other sources
          are separate lines with the same rule, delta solved from the mid: SPY quotes from DoltHub (lake.dolthub_option_quotes, a narrow
          chain, 2020–) and Alpaca’s indicative snapshots (lake.options_eod, not OPRA) once rows exist. SPY trades in dollars per share
          against SPX’s index points, so its spread share runs far lower: compare each line with itself.
        </p>
      }
    >
      <div className="px-2 pb-1">
        <EChart option={option} height={phone ? 240 : 280} />
      </div>
      <CoverageNote items={m.spx_quotes.spread_sources?.coverage ?? []} />
    </Panel>
  )
}

function LatestQuotes({ m }: { m: OptionsData }) {
  const p = usePalette()
  const phone = useIsPhone()
  const lq = m.latest_quotes ?? {}
  const tickers = Object.keys(lq)
  const [tk, setTk] = useState<string>('SPY')
  const [ti, setTi] = useState(0)
  const [all, setAll] = useState(false)
  const t = tickers.includes(tk) ? tk : tickers[0]
  const exps = t ? lq[t] : []
  const e = exps[Math.min(ti, exps.length - 1)]
  const rows = useMemo(() => {
    if (!e) return []
    const s = e.strikes
    return s.strike.map((k, i) => ({ strike: k, c_bid: s.c_bid[i], c_ask: s.c_ask[i], c_iv: s.c_iv[i], p_bid: s.p_bid[i], p_ask: s.p_ask[i], p_iv: s.p_iv[i] }))
  }, [e])
  const shown = useMemo(() => {
    if (all || !e) return rows
    return [...rows].sort((a, b) => Math.abs(a.strike - e.spot) - Math.abs(b.strike - e.spot)).slice(0, 15).sort((a, b) => a.strike - b.strike)
  }, [rows, all, e])
  const option = useMemo(() => {
    if (!e) return null
    const b = chartBase(p, phone, (v) => pct(v, 1))
    const xy = (k: 'c_iv' | 'p_iv') => rows.filter((r) => r[k] !== null).map((r) => [r.strike, r[k]])
    return {
      ...b,
      xAxis: { type: 'value', scale: true, ...axisStyle(p, phone), splitLine: { show: false }, axisLabel: { color: p.faint, hideOverlap: true } },
      yAxis: { type: 'value', scale: true, ...axisStyle(p, phone), axisLabel: { color: p.faint, formatter: (v: number) => pct(v, 0) } },
      tooltip: { ...b.tooltip, trigger: 'axis' },
      series: [
        line('Put IV', xy('p_iv'), p.neg, { showSymbol: true, symbolSize: 4, markLine: { silent: true, symbol: 'none', lineStyle: { color: p.faint, type: [3, 3], width: 1 }, label: { color: p.faint, fontSize: 10, formatter: `spot ${num(e.spot, 0)}` }, data: [{ xAxis: e.spot }] } }),
        line('Call IV', xy('c_iv'), p.accent, { showSymbol: true, symbolSize: 4 }),
      ],
    }
  }, [e, rows, p, phone])
  const ba = (b: number | null, a: number | null) => (b === null && a === null ? '—' : `${num(b, 2)} / ${num(a, 2)}`)
  return (
    <Panel
      pid="latest_chain"
      title="Latest SPY / SPX chain snapshot"
      sub={
        e
          ? `${t} on ${shortDate(e.date)}, expiry ${e.expiration} (${e.dte} days; nearest to ${e.target}): bid/ask and IV by strike within 6% of spot ${num(e.spot, 2)}.`
          : 'No SPY/SPX snapshot yet: lake.options_eod gains the SPY, SPX and SPXW 0–60 DTE chains from the next weekday option_snapshots run.'
      }
      right={
        e ? (
          <div className="flex flex-wrap items-center gap-2">
            {tickers.length > 1 && (
              <div className="w-32">
                <Segmented<string> label="Ticker" size="sm" value={t} onChange={setTk} options={tickers.map((x) => ({ value: x, label: x }))} />
              </div>
            )}
            {exps.length > 1 && (
              <div className="w-36">
                <Segmented<string> label="Expiry" size="sm" value={String(Math.min(ti, exps.length - 1))} onChange={(v) => setTi(Number(v))} options={exps.map((x, i) => ({ value: String(i), label: `${x.dte}d` }))} />
              </div>
            )}
          </div>
        ) : undefined
      }
      about={
        <p>
          lake.options_eod, Alpaca’s indicative feed (not OPRA NBBO), taken 15:30 ET on weekdays; SPX = the SPX and SPXW roots. IV is the
          feed’s when it has one, else solved from the mid by Black-Scholes-Merton (r = Treasury curve, q = SPY’s dividend yield); SPX rows
          carry no feed IV. Snapshots only exist from live runs: there is no history before the first one.
        </p>
      }
    >
      {e && option ? (
        <div className="grid gap-2 px-2 pb-3 lg:grid-cols-2">
          <EChart option={option} height={phone ? 220 : 300} />
          <div className="px-2">
            <SortTable
              rows={shown}
              rowKey={(r) => String(r.strike)}
              initialSort="strike"
              initialDir="asc"
              minWidth={320}
              cols={[
                { key: 'strike', label: 'Strike', align: 'left', render: (r) => <span className={cx('font-semibold', Math.abs(r.strike - e.spot) === Math.min(...shown.map((x) => Math.abs(x.strike - e.spot))) && 'text-accent')}>{num(r.strike, r.strike % 1 ? 1 : 0)}</span> },
                { key: 'c_bid', label: 'Call bid/ask', render: (r) => ba(r.c_bid, r.c_ask), sortable: false },
                { key: 'c_iv', label: 'Call IV', render: (r) => pct(r.c_iv, 1), wide: true },
                { key: 'p_bid', label: 'Put bid/ask', render: (r) => ba(r.p_bid, r.p_ask), sortable: false },
                { key: 'p_iv', label: 'Put IV', render: (r) => pct(r.p_iv, 1), wide: true },
              ]}
            />
            {rows.length > 15 && (
              <button type="button" onClick={() => setAll(!all)} className="mt-2 min-h-9 rounded-md border border-line px-2.5 text-xs text-muted hover:text-fg sm:min-h-7">
                {all ? 'Show 15 nearest spot' : `Show all ${rows.length} strikes`}
              </button>
            )}
          </div>
        </div>
      ) : null}
    </Panel>
  )
}
