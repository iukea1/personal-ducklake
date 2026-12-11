/* Market tab "Events" (#/market/events, GET /api/market/events, optlab/market_events.py): the Treasury curve,
   yields and slope history, upcoming FOMC/CPI/NFP releases, S&P 500 moves on release days vs normal days, and what
   SPY options price for the next release.
   New panels for this tab go in this file (and their data in optlab/market_events.py); see kit.tsx for the
   building blocks. */
import { useMemo, useState } from 'react'
import { pct, shortDate, signClass, spct } from '../../../lib/format'
import type { MarketData, MarketHistory } from '../../../types'
import { axisStyle, EChart, useIsPhone, usePalette } from '../../EChart'
import { Card, CardHeader, cx } from '../../ui'
import {
  AboutNote, catAxis, chartBase, ChartCard, type SortCol, SortTable, firstIndex, line, MiniStat, pairs, Panel, RangeSel, rangeStart, SectionTitle, signedAreas,
  type TabMeta, TabBody, timeAxes, tipFmt, useMarketTab, useRange,
} from '../kit'

interface EarnUpcoming {
  symbol: string
  name: string | null
  y_next: string
  y_timing: string | null
  sec_last: string | null
  sec_timing: string | null
  sec_cadence: string | null
  diff_days: number | null
  /** priced now (market_events.earn_now_sql): the symbol's newest option session, the straddle expiry, its move */
  now_date: string | null
  now_exp: string | null
  now_strike: number | null
  now_move: number | null
  /** sessions after now_date up to y_next (1 = the day before the reaction) */
  now_sessions: number | null
  /** history in lake.earnings_move (counted as earnings_move_stats); hist_symbol = whose rows (GOOGL -> GOOG) */
  hist_symbol: string | null
  hist_n: number | null
  hist_implied: number | null
  hist_realized: number | null
  /** median of realized / implied per event */
  hist_ratio: number | null
  hist_exceeded: number | null
  hist_last: string | null
}
/** Earnings season (market_events._earnings): SEC 8-K Item 2.02 releases next to Yahoo's calendar */
interface Earnings {
  weekly: { date: string[]; sec: (number | null)[]; yahoo: (number | null)[]; yahoo_scheduled: (number | null)[] }
  coverage: { members: 'current' | 'former'; n: number; sec_share: number; yahoo_share: number; sec_med: number | null; yahoo_med: number | null }[]
  upcoming: EarnUpcoming[]
  sec_span: { start: string; end: string; releases: number }
  ahead_days: number
  start: string
  hist_min_n: number
}

export interface EventsData extends TabMeta {
  earnings?: Earnings
  history: Pick<MarketHistory, 'date' | 'r_3m' | 'r_2y' | 'r_10y' | 'slope_10y_2y' | 'slope_10y_3m'>
  rates: MarketData['rates']
  events: MarketData['events']
  moves: {
    through: string | null
    stats: MoveStat[]
    roll: Record<Grp, { date: string[]; med: number[] }>
    dist: { period: Period; grp: Grp; bin: number; share: number }[]
    recent: { date: string; grp: Grp; r: number }[]
  }
  priced: Priced
}

type Grp = 'CPI' | 'FOMC' | 'NFP' | 'Normal'
type Period = '2y' | 'all'
interface MoveStat {
  period: Period
  grp: Grp
  n: number
  since: string
  med: number
  mean: number
  share_1pct: number
  mean_signed: number
  ratio_med: number
  ratio_mean: number
}
interface Priced {
  asof?: string
  event_date?: string
  event_type?: Grp
  event_time_et?: string | null
  detail?: string | null
  session?: string
  sess_to_event?: number
  e_exp?: string | null
  e_n?: number | null
  e_strike?: number | null
  e_straddle?: number | null
  spot?: number | null
  e_move?: number | null
  f_exp?: string | null
  f_n?: number | null
  normal_ts?: number | null
  normal_rv?: number | null
  event_ts?: number | null
  event_rv?: number | null
  ratio_ts?: number | null
  rv_since?: string | null
  rv_through?: string | null
  hist_2y: MoveStat | null
  hist_all: MoveStat | null
  vix9_vix: { last?: number; date?: string; pct?: number; med?: number }
  term: { date: string; n: number; move: number | null; fwd_move: number | null }[]
}

export default function Events() {
  const q = useMarketTab<EventsData>('events')
  return (
    <TabBody q={q} skeleton={2}>
      {(m) => (
        <>
          <RatesSection m={m} />
          <EventMoves m={m} />
          {m.earnings && <EarningsSection e={m.earnings} />}
          <AboutNote>
            <p>
              Treasury par yields per session from lake.rates_daily (fractions shown as %); the macro calendar is lake.macro_events
              (scheduled FOMC decisions, CPI and nonfarm payrolls, times in ET). Event-day moves are SPX closes
              (lake.silver.index_prices); the priced move is from SPY option closes (lake.silver.option_bars). Lake snapshot {m.snapshot}, built in{' '}
              {m.seconds.toFixed(1)} s, cached 15 minutes.
            </p>
          </AboutNote>
        </>
      )}
    </TabBody>
  )
}

/* ------------------------------------------------------------------------------------- rates & calendar */

function RatesSection({ m }: { m: EventsData }) {
  return (
    <>
      <SectionTitle id="mk-rates" pid="rates" title="Rates & calendar" sub="US Treasury par yields per session (lake.rates_daily) and scheduled macro releases (lake.macro_events)." />
      <div className="grid gap-4 lg:grid-cols-3">
        <CurveChart m={m} />
        <RatesHistory m={m} />
        <Upcoming m={m} />
      </div>
    </>
  )
}

function CurveChart({ m }: { m: EventsData }) {
  const p = usePalette()
  const phone = useIsPhone()
  const option = useMemo(() => {
    const c = m.rates.curve
    const colors = [p.accent, p.bench, p.faint]
    return {
      ...chartBase(p, phone, (v) => pct(v, 2)),
      xAxis: { type: 'category', data: c[0]?.tenors ?? [], boundaryGap: false, ...axisStyle(p, phone), splitLine: { show: false } },
      yAxis: { type: 'value', scale: true, ...axisStyle(p, phone), axisLabel: { color: p.faint, formatter: (v: number) => pct(v, 1) } },
      series: c.map((x, i) => ({
        name: `${x.label} (${shortDate(x.date)})`,
        type: 'line',
        data: x.rates,
        symbol: 'circle',
        symbolSize: i === 0 ? 7 : 5,
        lineStyle: { width: i === 0 ? 2.2 : 1.4, color: colors[i], type: i === 2 ? [4, 3] : 'solid' },
        itemStyle: { color: colors[i], borderColor: p.panel, borderWidth: 1.5 },
        z: 10 - i,
      })),
      legend: { ...chartBase(p, phone, String).legend, left: 0, right: undefined },
    }
  }, [m, p, phone])
  return (
    <Card className="min-w-0">
      <CardHeader title="Treasury yield curve" sub="Today vs one month and one year ago" />
      <div className="px-2 pb-3">
        <EChart option={option} height={phone ? 240 : 280} />
      </div>
    </Card>
  )
}

function RatesHistory({ m }: { m: EventsData }) {
  const p = usePalette()
  const phone = useIsPhone()
  const [range, setRange] = useRange('5Y')
  const option = useMemo(() => {
    const h = m.history
    const start = rangeStart(m.as_of, range)
    const i0 = firstIndex(h.date, start)
    const ax = timeAxes(p, phone, (v) => pct(v, 0))
    const b = chartBase(p, phone, (v) => pct(v, 2))
    return {
      ...b,
      tooltip: { ...b.tooltip, valueFormatter: undefined, formatter: tipFmt([(v) => pct(v, 2)], [4, 5]) },
      axisPointer: { link: [{ xAxisIndex: 'all' }] },
      grid: [
        { left: 8, right: phone ? 8 : 16, top: 32, height: '48%', containLabel: true },
        { left: 8, right: phone ? 8 : 16, top: '70%', bottom: 8, containLabel: true },
      ],
      xAxis: [
        { ...ax.xAxis, gridIndex: 0, axisLabel: { show: false } },
        { ...ax.xAxis, gridIndex: 1 },
      ],
      yAxis: [
        { ...ax.yAxis, gridIndex: 0, axisLabel: { color: p.faint, formatter: (v: number) => pct(v, 1) } },
        { ...ax.yAxis, gridIndex: 1, scale: false, splitNumber: 2, axisLabel: { color: p.faint, formatter: (v: number) => pct(v, 1) }, name: '10Y − 2Y', nameTextStyle: { color: p.faint, align: 'left' } },
      ],
      series: [
        line('3M', pairs(h.date, h.r_3m, i0), p.faint),
        line('2Y', pairs(h.date, h.r_2y, i0), p.series[0]),
        line('10Y', pairs(h.date, h.r_10y, i0), p.series[1]),
        ...signedAreas('10Y − 2Y', pairs(h.date, h.slope_10y_2y, i0), p.series[3], p.neg, 1),
      ],
    }
  }, [m, p, phone, range])
  return (
    <Card className="min-w-0">
      <CardHeader title="Yields and curve slope" sub="Below zero (red) = inverted curve" right={<RangeSel value={range} onChange={setRange} />} />
      <div className="px-2 pb-3">
        <EChart option={option} height={phone ? 280 : 280} />
      </div>
    </Card>
  )
}

const KIND_STYLE: Record<string, string> = {
  FOMC: 'border-accent/40 bg-accent-soft text-fg',
  CPI: 'border-warn/40 bg-warn/10 text-fg',
  NFP: 'border-line-strong bg-raised text-fg',
}
const KIND_TEXT: Record<string, string> = {
  FOMC: 'Fed rate decision',
  CPI: 'Consumer prices',
  NFP: 'Jobs report',
}

function Upcoming({ m }: { m: EventsData }) {
  return (
    <Card className="min-w-0">
      <CardHeader title="Upcoming macro releases" sub="Scheduled FOMC decisions, CPI and payrolls (ET)" />
      <ol className="flex flex-col px-4 pb-4">
        {m.events.length === 0 && <li className="text-sm text-faint">No scheduled releases in lake.macro_events.</li>}
        {m.events.map((e) => {
          const wd = new Date(`${e.date}T12:00:00Z`).toLocaleDateString('en-US', { weekday: 'short', timeZone: 'UTC' })
          return (
            <li key={`${e.date}-${e.kind}`} className="flex items-start gap-3 border-b border-line/60 py-2 last:border-0">
              <span className={cx('mt-0.5 inline-flex w-14 shrink-0 justify-center rounded-md border px-1.5 py-0.5 text-[11px] font-semibold', KIND_STYLE[e.kind] ?? KIND_STYLE.NFP)}>
                {e.kind}
              </span>
              <div className="min-w-0 flex-1">
                <div className="text-[13px] text-fg">
                  {wd} {shortDate(e.date)}
                  {e.time_et ? <span className="text-muted"> · {e.time_et}</span> : null}
                </div>
                <div className="truncate text-xs text-faint" title={e.detail ?? undefined}>
                  {KIND_TEXT[e.kind] ?? e.kind}
                  {e.detail ? ` · ${e.detail}` : ''}
                </div>
              </div>
              <div className="shrink-0 text-right text-xs text-muted tabular-nums">
                {e.sessions === 0 ? 'today' : `${e.sessions} sess.`}
                <div className="text-faint">{e.days === 0 ? '' : `${e.days} d`}</div>
              </div>
            </li>
          )
        })}
      </ol>
    </Card>
  )
}

/* ------------------------------------------------------------------------------------- event-day moves */

const GRPS: Grp[] = ['CPI', 'FOMC', 'NFP', 'Normal']
const GRP_TEXT: Record<Grp, string> = { CPI: 'CPI days', FOMC: 'FOMC days', NFP: 'Payrolls days', Normal: 'Normal days' }
const BIN_LABELS = Array.from({ length: 13 }, (_, i) => (i === 12 ? '3%+' : `${(i * 0.25).toFixed(2).replace(/0$/, '')}`))

function useGrpColors() {
  const p = usePalette()
  return { CPI: p.warn, FOMC: p.accent, NFP: p.series[3], Normal: p.faint } as Record<Grp, string>
}

/** A two-way segmented switch, styled like RangeSel. */
function Seg<T extends string>({ value, onChange, options }: { value: T; onChange: (v: T) => void; options: [T, string][] }) {
  return (
    <div role="radiogroup" aria-label="Period" className="flex rounded-lg border border-line bg-panel-2 p-0.5">
      {options.map(([v, label]) => (
        <button
          key={v}
          type="button"
          role="radio"
          aria-checked={value === v}
          onClick={() => onChange(v)}
          className={cx(
            'min-h-9 rounded-md px-2 text-xs transition-colors duration-150 sm:min-h-7',
            value === v ? 'bg-raised font-medium text-fg shadow-sm ring-1 ring-line-strong' : 'text-muted hover:text-fg',
          )}
        >
          {label}
        </button>
      ))}
    </div>
  )
}

function EventMoves({ m }: { m: EventsData }) {
  const [period, setPeriod] = useState<Period>('2y')
  const since = m.moves.stats.find((s) => s.period === 'all' && s.grp === 'Normal')?.since
  return (
    <>
      <SectionTitle
        id="mk-ev-moves"
        title="Event days: how much does the S&P 500 move?"
        sub={`Close-to-close S&P 500 moves on CPI, FOMC and payrolls days vs normal sessions, since ${shortDate(since)} (lake.macro_events coverage), and what SPY options price for the next release.`}
      />
      <div className="grid gap-4 lg:grid-cols-5">
        <PricedCard m={m} />
        <MoveStats m={m} period={period} setPeriod={setPeriod} />
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        <RollingMedians m={m} />
        <MoveDist m={m} period={period} setPeriod={setPeriod} />
      </div>
    </>
  )
}

function MoveStats({ m, period, setPeriod }: { m: EventsData; period: Period; setPeriod: (p: Period) => void }) {
  const colors = useGrpColors()
  const rows = GRPS.map((g) => m.moves.stats.find((s) => s.period === period && s.grp === g)).filter((x): x is MoveStat => !!x)
  const ev = rows.filter((r) => r.grp !== 'Normal')
  const top = [...ev].sort((a, b) => b.ratio_med - a.ratio_med)[0]
  const normal = rows.find((r) => r.grp === 'Normal')
  const span = period === '2y' ? 'over the last 2 years' : `since ${shortDate(normal?.since)}`
  const takeaway =
    top && normal
      ? `${GRP_TEXT[top.grp]} move the most ${span}: median ${pct(top.med, 2)} vs ${pct(normal.med, 2)} on normal days (${top.ratio_med.toFixed(2)}×). ` +
        ev
          .filter((r) => r !== top)
          .map((r) => `${r.grp} ${pct(r.med, 2)} (${r.ratio_med.toFixed(2)}×)`)
          .join(', ') +
        '.'
      : 'No event-day statistics.'
  return (
    <Panel
      className="lg:col-span-3"
      pid="event_moves"
      title="Event-day moves vs normal days"
      sub={takeaway}
      right={<Seg value={period} onChange={setPeriod} options={[['2y', 'Last 2Y'], ['all', 'Since 2016']]} />}
      about={
        <>
          <p>
            |move| = absolute SPX close-to-close return. Each release maps to the first session on or after its date: CPI and
            payrolls come out at 08:30 ET (before the open) and scheduled FOMC decisions at 14:00 ET (before the 16:00 close), so
            that session's close-to-close move holds the reaction. Releases on a market holiday land on the next session.
          </p>
          <p>
            Unscheduled FOMC actions (Oct 2019, 2020, Aug 2025) are left out of both the FOMC and the normal group. A session with
            two releases counts in both. Normal = sessions with none of the three. Ratio = median |move| / normal days' median.
          </p>
        </>
      }
    >
      <div className="overflow-x-auto px-4 pb-2">
        <table className="w-full min-w-[420px] text-[13px]">
          <thead>
            <tr className="border-b border-line text-xs text-faint">
              <th className="py-1.5 text-left font-medium">Days</th>
              <th className="py-1.5 text-right font-medium">n</th>
              <th className="py-1.5 text-right font-medium">Median |move|</th>
              <th className="py-1.5 text-right font-medium">Mean |move|</th>
              <th className="py-1.5 text-right font-medium">|move| &gt; 1%</th>
              <th className="py-1.5 text-right font-medium">vs normal</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.grp} className={cx('border-b border-line/60 last:border-0', r.grp === 'Normal' && 'text-muted')}>
                <td className="py-1.5 text-left">
                  <span className="mr-2 inline-block size-2 rounded-full align-middle" style={{ background: colors[r.grp] }} aria-hidden="true" />
                  <span className="font-medium text-fg">{GRP_TEXT[r.grp]}</span>
                </td>
                <td className="py-1.5 text-right tabular-nums">{r.n.toLocaleString()}</td>
                <td className="py-1.5 text-right text-fg tabular-nums">{pct(r.med, 2)}</td>
                <td className="py-1.5 text-right tabular-nums">{pct(r.mean, 2)}</td>
                <td className="py-1.5 text-right tabular-nums">{pct(r.share_1pct, 0)}</td>
                <td className={cx('py-1.5 text-right tabular-nums', r.grp !== 'Normal' && r.ratio_med >= 1.2 && 'font-semibold text-warn')}>
                  {r.grp === 'Normal' ? '1.00×' : `${r.ratio_med.toFixed(2)}×`}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="px-4 pb-3">
        <div className="mb-1 text-[11px] font-medium tracking-wide text-faint uppercase">Latest releases</div>
        <div className="flex flex-wrap gap-1.5">
          {m.moves.recent.map((r) => (
            <span key={`${r.date}-${r.grp}`} className="inline-flex items-center gap-1.5 rounded-md border border-line bg-panel-2 px-2 py-1 text-xs">
              <span className="size-2 rounded-full" style={{ background: colors[r.grp] }} aria-hidden="true" />
              <span className="text-muted">
                {r.grp} {shortDate(r.date)}
              </span>
              <span className={cx('font-medium tabular-nums', signClass(r.r))}>{spct(r.r, 2)}</span>
            </span>
          ))}
        </div>
      </div>
    </Panel>
  )
}

function RollingMedians({ m }: { m: EventsData }) {
  const p = usePalette()
  const phone = useIsPhone()
  const colors = useGrpColors()
  const [range, setRange] = useRange('Max')
  const option = useMemo(() => {
    const start = rangeStart(m.as_of, range)
    return {
      ...chartBase(p, phone, (v) => pct(v, 2)),
      ...timeAxes(p, phone, (v) => pct(v, 1)),
      series: GRPS.map((g) => {
        const r = m.moves.roll[g]
        return line(GRP_TEXT[g], pairs(r.date, r.med, firstIndex(r.date, start)), colors[g], {
          step: g === 'Normal' ? undefined : 'end',
          lineStyle: { width: g === 'Normal' ? 1.4 : 1.8, color: colors[g], type: g === 'Normal' ? [4, 3] : 'solid' },
        })
      }),
    }
  }, [m, p, phone, range, colors])
  const last = Object.fromEntries(GRPS.map((g) => [g, m.moves.roll[g].med.at(-1)])) as Record<Grp, number | undefined>
  const ev = GRPS.filter((g) => g !== 'Normal').sort((a, b) => (last[b] ?? 0) - (last[a] ?? 0))
  return (
    <ChartCard
      pid="event_moves"
      title="Trend: rolling 2-year median |move|"
      sub={`Now: ${ev.map((g) => `${g} ${pct(last[g], 2)}`).join(', ')}; normal days ${pct(last.Normal, 2)}.`}
      option={option}
      range={[range, setRange]}
      ranges={['5Y', 'Max']}
      height={[240, 280]}
      about={
        <p>
          On each release session, the median |move| of that release type over the preceding 730 days (about 24 CPI or payrolls
          releases, 16 FOMC decisions); normal days are sampled at each month's last session. Starts two years after coverage
          begins.
        </p>
      }
    />
  )
}

function MoveDist({ m, period, setPeriod }: { m: EventsData; period: Period; setPeriod: (p: Period) => void }) {
  const p = usePalette()
  const phone = useIsPhone()
  const colors = useGrpColors()
  const option = useMemo(() => {
    const share = (g: Grp, b: number) => m.moves.dist.find((x) => x.period === period && x.grp === g && x.bin === b)?.share ?? 0
    const b = chartBase(p, phone, (v) => pct(v, 1))
    return {
      ...b,
      tooltip: { ...b.tooltip, formatter: undefined },
      grid: { left: 8, right: 8, top: 32, bottom: 22, containLabel: true },
      xAxis: catAxis(p, phone, BIN_LABELS, {
        name: '|move| from (%)',
        nameLocation: 'middle',
        nameGap: 26,
        nameTextStyle: { color: p.faint },
        axisLabel: { color: p.faint, interval: phone ? 1 : 0 },
      }),
      yAxis: { type: 'value', ...axisStyle(p, phone), splitNumber: 3, axisLabel: { color: p.faint, formatter: (v: number) => pct(v, 0) } },
      series: GRPS.map((g) => ({
        name: GRP_TEXT[g],
        type: 'bar',
        data: BIN_LABELS.map((_, i) => share(g, i)),
        itemStyle: { color: colors[g], borderRadius: [2, 2, 0, 0] },
        barGap: '8%',
        barCategoryGap: '22%',
      })),
    }
  }, [m, p, phone, period, colors])
  const big = (g: Grp) => m.moves.stats.find((s) => s.period === period && s.grp === g)?.share_1pct
  return (
    <ChartCard
      pid="event_moves"
      title="Distribution of |move|"
      sub={`Share of days per 0.25% bucket. Moves over 1%: CPI ${pct(big('CPI'), 0)}, FOMC ${pct(big('FOMC'), 0)}, payrolls ${pct(big('NFP'), 0)}, normal ${pct(big('Normal'), 0)}.`}
      option={option}
      right={<Seg value={period} onChange={setPeriod} options={[['2y', 'Last 2Y'], ['all', 'Since 2016']]} />}
      height={[240, 280]}
      about={<p>Each group's bars sum to 100%. The last bucket holds every move of 3% or more.</p>}
    />
  )
}

function PricedCard({ m }: { m: EventsData }) {
  const p = usePalette()
  const phone = useIsPhone()
  const x = m.priced
  const h = x.hist_2y
  const kind = x.event_type ?? 'Next release'
  const wd = x.session ? new Date(`${x.session}T12:00:00Z`).toLocaleDateString('en-US', { weekday: 'short', timeZone: 'UTC' }) : ''
  const has = x.e_move !== null && x.e_move !== undefined
  const ev = x.event_ts ?? x.event_rv
  const takeaway = !x.event_type
    ? 'No upcoming release in lake.macro_events.'
    : !has
      ? `No SPY option closes for an expiry on or after ${shortDate(x.session)} on ${shortDate(x.asof)}, so the priced move can't be computed.`
      : `Options price about ±${pct(ev, 2)} for ${wd} ${shortDate(x.session)} ${kind} alone (±${pct(x.normal_ts ?? x.normal_rv, 2)} on a normal day now).` +
        (h ? ` ${kind} days have moved ${pct(h.med, 2)} median, ${pct(h.mean, 2)} mean over the last 2 years.` : '')
  const option = useMemo(() => {
    const t = x.term.slice(0, phone ? 8 : 12)
    const b = chartBase(p, phone, (v) => pct(v, 2))
    return {
      ...b,
      tooltip: { ...b.tooltip, formatter: undefined },
      grid: { left: 8, right: 8, top: 12, bottom: 8, containLabel: true },
      xAxis: catAxis(p, phone, t.map((r) => shortDate(r.date).replace(/ '\d\d$/, '')), { axisLabel: { color: p.faint, interval: 0, rotate: phone ? 45 : 30 } }),
      yAxis: { type: 'value', ...axisStyle(p, phone), splitNumber: 3, axisLabel: { color: p.faint, formatter: (v: number) => pct(v, 1) } },
      series: [
        {
          name: 'Implied move per session',
          type: 'bar',
          data: t.map((r) => ({ value: r.fwd_move, itemStyle: { color: r.date === x.e_exp ? p.warn : p.bench, borderRadius: [3, 3, 0, 0] } })),
          barCategoryGap: '25%',
        },
      ],
    }
  }, [x, p, phone])
  return (
    <Panel
      className="lg:col-span-2"
      pid="priced_release"
      title={`Priced for the next release: ${kind}${x.session ? ` ${wd} ${shortDate(x.session)}` : ''}`}
      sub={takeaway}
      about={
        <>
          <p>
            SPY options on {shortDate(x.asof)} (the newest option session; bar closes, so a stale last trade can skew a leg). For
            each expiry in the next 30 days: the at-the-money straddle (strike nearest the spot, both legs traded) / spot = the
            expected absolute move to expiry. The release maps to the first expiry on or after its session ({shortDate(x.e_exp)},{' '}
            {x.e_n ?? '—'} sessions away). σ = move / √(2/π).
          </p>
          <p>
            Event only: σ<sub>event</sub>² = σ<sub>straddle</sub>² − (n − 1)·σ<sub>normal</sub>², shown as an expected absolute
            move. σ<sub>normal</sub> from the term structure = the forward variance per session from {shortDate(x.e_exp)} to{' '}
            {shortDate(x.f_exp)} (before the following release); or from SPX realized vol over the 20 normal sessions{' '}
            {shortDate(x.rv_since)}–{shortDate(x.rv_through)}. The Friday-to-Monday session also carries the weekend, so the first
            bar is high. Compare like with like: implied event / normal = {x.ratio_ts?.toFixed(2) ?? '—'}× vs {h?.ratio_mean.toFixed(2) ?? '—'}×
            for realized mean |move| of {kind} days over 2 years.
          </p>
          <p>VIX9D / VIX above its usual level means short-dated options carry a premium, often around a release.</p>
        </>
      }
    >
      <div className="grid grid-cols-2 gap-2 px-4">
        <MiniStat
          label="Straddle to expiry"
          value={has ? `±${pct(x.e_move, 2)}` : '—'}
          sub={has ? `${shortDate(x.e_exp)}, ${x.e_n} sessions · $${x.e_straddle?.toFixed(2)} @ ${x.e_strike}` : 'no data'}
        />
        <MiniStat
          label={`${kind} alone`}
          dot={p.warn}
          value={ev !== null && ev !== undefined ? `±${pct(ev, 2)}` : '—'}
          sub={`term ${x.event_ts ? `±${pct(x.event_ts, 2)}` : '—'} · realized ${x.event_rv ? `±${pct(x.event_rv, 2)}` : '—'}`}
        />
        <MiniStat
          label={`${kind} days, 2Y`}
          value={h ? pct(h.med, 2) : '—'}
          sub={h ? `median |move|; mean ${pct(h.mean, 2)}, n ${h.n}` : 'no history'}
        />
        <MiniStat
          label="VIX9D / VIX"
          value={x.vix9_vix.last?.toFixed(2) ?? '—'}
          sub={x.vix9_vix.pct !== undefined ? `${Math.round(x.vix9_vix.pct * 100)}th pct of 1Y (median ${x.vix9_vix.med?.toFixed(2)})` : undefined}
        />
      </div>
      <div className="px-4 pt-3 text-[11px] font-medium tracking-wide text-faint uppercase">Implied move per session, by SPY expiry</div>
      <div className="px-2 pb-2">
        <EChart option={option} height={phone ? 150 : 160} />
      </div>
    </Panel>
  )
}

/* ------------------------------------------------------------------------------------- earnings season */

const TIMING: Record<string, string> = { before_open: 'before open', during_market: 'during market', after_close: 'after close' }

function EarningsSection({ e }: { e: Earnings }) {
  const former = e.coverage.find((x) => x.members === 'former')
  const w = e.weekly
  const nextWeek = w.yahoo_scheduled.findIndex((v, i) => v !== null && (w.sec[i] === null || w.sec[i] === undefined))
  return (
    <>
      <SectionTitle
        id="mk-earnings"
        title="Earnings season"
        sub={`Company earnings releases per week: SEC 8-K Item 2.02 filings as filed (${e.sec_span.releases.toLocaleString()} first-of-quarter releases by listed issuers, ${shortDate(e.sec_span.start)} to ${shortDate(e.sec_span.end)}) next to Yahoo's earnings calendar, which also has the scheduled dates.${nextWeek >= 0 ? ` Week of ${shortDate(w.date[nextWeek])}: ${w.yahoo_scheduled[nextWeek]} scheduled (Yahoo).` : ''}`}
      />
      <EarningsWeekly e={e} />
      <EarningsUpcoming e={e} />
      {former && (
        <p className="px-1 text-xs text-muted">
          Coverage: of the {former.n} companies that left the S&amp;P 500 since 2017 (lake.sp500_membership), {pct(former.sec_share, 0)} have SEC 8-K
          earnings releases in the lake and {pct(former.yahoo_share, 0)} have Yahoo earnings dates (Yahoo drops delisted symbols); current members:
          {' '}{pct(e.coverage.find((x) => x.members === 'current')?.sec_share, 0)} vs {pct(e.coverage.find((x) => x.members === 'current')?.yahoo_share, 0)}.
        </p>
      )}
    </>
  )
}

function EarningsWeekly({ e }: { e: Earnings }) {
  const p = usePalette()
  const phone = useIsPhone()
  const [range, setRange] = useRange('1Y')
  const w = e.weekly
  const end = w.date[w.date.length - 1]
  const option = useMemo(() => {
    const i0 = firstIndex(w.date, rangeStart(end, range))
    const b = chartBase(p, phone, (v) => v.toLocaleString())
    const bar = (name: string, vals: (number | null)[], color: string, extra: Record<string, unknown> = {}) => ({
      name, type: 'bar', data: pairs(w.date, vals, i0), itemStyle: { color }, barGap: '-100%', barMaxWidth: 10, emphasis: { disabled: true }, ...extra,
    })
    return {
      ...b,
      ...timeAxes(p, phone, (v) => v.toLocaleString(), { scale: false, min: 0 }),
      series: [
        bar('SEC 8-K releases (as filed)', w.sec, p.accent),
        line('Yahoo earnings dates', pairs(w.date, w.yahoo, i0), p.series[5], { lineStyle: { width: 1.4, color: p.series[5] } }),
        bar('Yahoo scheduled', w.yahoo_scheduled, p.faint, { itemStyle: { color: p.faint, opacity: 0.5 } }),
      ],
    }
  }, [w, end, range, p, phone])
  return (
    <ChartCard
      pid="earnings_weekly"
      title={`Earnings releases per week, ${e.start.slice(0, 4)}–`}
      sub="Bars: issuers whose first 8-K Item 2.02 of the quarter has its reaction session that week (SEC). Line: symbols with a Yahoo earnings date that week. Grey bars ahead: Yahoo's scheduled dates."
      option={option}
      range={[range, setRange]}
      ranges={['1Y', '5Y', 'Max']}
      height={[240, 280]}
      about={
        <>
          <p>
            <b>SEC</b>: lake.earnings_releases_sec, every 8-K whose items include 2.02 (Results of Operations), dated by EDGAR acceptance;
            the reaction session is that session when filed before 16:00 ET, else the next one. A second 2.02 within 30 days of the previous
            (pre-announcements, updates) is left out; only issuers with a lake price symbol at the filing count (listed stocks, 2016 on), and
            delisted companies are included. <b>Yahoo</b>: lake.earnings_latest, the latest observation of each Yahoo earnings event; Yahoo
            drops many delisted symbols and lists funds and foreign issuers the SEC series does not, so the two counts differ.
          </p>
          <p>Weeks are ISO weeks (Monday) of the reaction session; the newest SEC week is partial until the nightly SEC load.</p>
        </>
      }
    />
  )
}

const NOW_TIP =
  "ATM straddle / spot on the symbol's newest option session, at the first expiry on or after the Yahoo date; the small number = sessions until the reaction. " +
  'Taken that many sessions early, so it also prices ordinary moves and reads high against history (taken the day before). Last trades, not quotes.'

/** moved more than priced: median realized / implied above 1 over enough releases */
const hot = (r: EarnUpcoming, minN: number) => (r.hist_n ?? 0) >= minN && (r.hist_ratio ?? 0) > 1

function EarningsUpcoming({ e }: { e: Earnings }) {
  const cols: SortCol<EarnUpcoming>[] = [
    {
      key: 'symbol',
      label: 'Company',
      align: 'left',
      render: (r) => (
        <div className="max-w-[10rem] min-w-0 sm:max-w-[14rem]">
          <span className="font-semibold text-fg">{r.symbol}</span>
          <div className="truncate text-[11px] text-faint" title={r.name ?? undefined}>{r.name ?? ''}</div>
        </div>
      ),
    },
    { key: 'y_next', label: 'Yahoo date', title: "Yahoo's scheduled reaction session", render: (r) => <span>{shortDate(r.y_next)} <span className="text-[11px] text-faint">{TIMING[r.y_timing ?? ''] ?? ''}</span></span> },
    { key: 'sec_last', label: 'Last 8-K', wide: true, title: 'Reaction session of the last SEC 8-K Item 2.02 release', render: (r) => <span className="text-muted">{shortDate(r.sec_last)}</span> },
    { key: 'sec_timing', label: 'Usual (SEC)', wide: true, title: 'Most common timing of the last 4 SEC releases', render: (r) => <span className="text-muted">{TIMING[r.sec_timing ?? ''] ?? '—'}</span> },
    {
      key: 'diff_days',
      label: 'vs cadence',
      title: 'Yahoo date minus the SEC cadence estimate (last release + median gap of the last 8), in days',
      render: (r) => <span className={cx(Math.abs(r.diff_days ?? 0) > 10 && 'text-neg')}>{r.diff_days === null ? '—' : `${r.diff_days > 0 ? '+' : ''}${r.diff_days}d`}</span>,
    },
    {
      key: 'now_move',
      label: 'Priced now',
      title: NOW_TIP,
      render: (r) =>
        r.now_move === null ? (
          <span className="text-faint">—</span>
        ) : (
          <span title={`${shortDate(r.now_date)} straddle, ${shortDate(r.now_exp)} expiry @ ${r.now_strike}`}>
            ±{pct(r.now_move, 1)} <span className="text-[11px] text-faint">{r.now_sessions}s</span>
          </span>
        ),
    },
    {
      key: 'hist_implied',
      label: 'Hist. implied',
      wide: true,
      title: 'Median implied move of past releases (lake.earnings_move): ATM straddle / spot the session before the reaction',
      render: (r) => <span className="text-muted">{r.hist_implied === null ? '—' : `±${pct(r.hist_implied, 1)}`}</span>,
    },
    {
      key: 'hist_ratio',
      label: 'Real./impl.',
      title: `Median of realized / implied move per past release. Tinted when above 1 with at least ${e.hist_min_n} releases: the stock moved more than its options priced`,
      render: (r) => (
        <span className={cx(hot(r, e.hist_min_n) ? 'font-semibold text-warn' : (r.hist_n ?? 0) < e.hist_min_n && 'text-faint')}>
          {r.hist_ratio === null ? '—' : `${r.hist_ratio.toFixed(2)}×`}
          {r.hist_symbol && r.hist_symbol !== r.symbol ? <span className="text-[11px] text-faint"> {r.hist_symbol}</span> : null}
        </span>
      ),
    },
    {
      key: 'hist_exceeded',
      label: 'Exceeded',
      wide: true,
      title: 'Share of past releases whose realized move exceeded the implied move',
      render: (r) => <span className="text-muted">{pct(r.hist_exceeded, 0)}</span>,
    },
    {
      key: 'hist_n',
      label: 'n',
      wide: true,
      title: `Past releases counted (straddle expiring at most 7 days after the reaction session); under ${e.hist_min_n}: n too small`,
      render: (r) => <span className={cx((r.hist_n ?? 0) < e.hist_min_n ? 'text-faint' : 'text-muted')}>{r.hist_n ?? '—'}</span>,
    },
  ]
  const nHot = e.upcoming.filter((r) => hot(r, e.hist_min_n)).length
  return (
    <Panel
      pid="earnings_upcoming"
      title={`S&P 500: next ${e.ahead_days} days`}
      sub={`${e.upcoming.length} current S&P 500 members have a Yahoo earnings date in the next ${e.ahead_days} days, shown next to their SEC history (as filed), what their options price now and how past releases compared with what was priced (${nHot} moved more than priced, median, with at least ${e.hist_min_n} releases).`}
      about={
        <>
          <p>
            Dates: Yahoo's calendar (lake.earnings_latest). SEC columns: lake.earnings_releases_sec for the same issuer (by CIK): the last release's
            reaction session, the most common timing of the last 4, and the Yahoo date minus the cadence estimate (last release + the median gap
            of the last 8 releases; red when more than 10 days apart, worth checking). Members: lake.sp500_membership today.
          </p>
          <p>
            Priced now: on the symbol's newest option session, the ATM straddle / spot at the earliest expiration on or after the Yahoo date
            where a call and a put both traded at one strike within 10% of spot (strike nearest spot), as in lake.earnings_move; the small
            number is the sessions from that option session to the reaction session. History (lake.earnings_move, 2024-02 on, counted as
            lake.earnings_move_stats: straddle expiring at most 7 days after the reaction): median implied move, median of realized / implied
            per release (amber when above 1 with at least {e.hist_min_n} releases), share of releases that exceeded the implied move, and n.
            A share class without its own rows shows the issuer's other class (named next to the ratio).
          </p>
          <p>
            <b>Not like for like:</b> history's implied move is taken the session before the reaction; "priced now" is taken that many sessions
            earlier and also holds those sessions' ordinary moves, so it reads high against history until the day before. Option prices are
            last trades (bar closes), not quotes. Descriptive: no study tested these numbers as a trade signal.
          </p>
        </>
      }
    >
      <div className="max-h-[340px] overflow-y-auto px-4 pb-3">
        {e.upcoming.length ? <SortTable rows={e.upcoming} cols={cols} rowKey={(r) => r.symbol} initialSort="y_next" initialDir="asc" /> : <p className="text-xs text-faint">None scheduled.</p>}
      </div>
    </Panel>
  )
}
