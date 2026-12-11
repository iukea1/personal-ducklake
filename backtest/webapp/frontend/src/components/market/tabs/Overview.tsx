/* Market tab "Overview" (#/market or #/market/overview, GET /api/market/overview, optlab/market_overview.py): the
   market-state band, six tiles, a headline row linking into the other tabs, and "What happened next": past sessions
   that matched today's VIX percentile, VIX term structure, SPX trend and drawdown, and the S&P 500 afterwards; then
   "Credit risk vs option volatility", a one-stock look-up (CreditLookup.tsx, GET /api/credit/{symbol}).
   New panels for this tab go in this file (and their data in optlab/market_overview.py); see kit.tsx. */
import { useMemo, useState } from 'react'
import { longDate, num, pct, shortDate, signClass, spct } from '../../../lib/format'
import { useStore } from '../../../store'
import type { MarketBreadthDay, MarketData, MarketReturns, MarketVolStat } from '../../../types'
import { EChart, useIsPhone, usePalette } from '../../EChart'
import { Banner, Button, Card, cx, Segmented } from '../../ui'
import {
  AboutNote, catAxis, chartBase, MiniStat, Panel, SectionTitle, type SortCol, SortTable, StatTile, type TabMeta, TabBody,
  timeAxes, useMarketTab,
  type CboePc, ordPct,
} from '../kit'
import { tabHref } from '../tabStore'
import { CreditLookup } from './CreditLookup'

/* ------------------------------------------------------------------------------------- payload types */

type Col = (number | null)[]
type SetId = 'all' | 'three' | 'two' | 'base'
type HKey = 'f1w' | 'f1m' | 'f3m' | 'f6m'
type DimKey = 'vix' | 'term' | 'trend' | 'dd'

interface WnStat {
  set: SetId
  basis: 'days' | 'episodes'
  h: HKey
  n: number
  median: number | null
  mean: number | null
  pct_pos: number | null
  worst: number | null
  best: number | null
  p25: number | null
  p75: number | null
}

interface WnRisk {
  set: SetId
  basis: 'days' | 'episodes'
  n_1m: number
  mae1m_median: number | null
  mae1m_worst: number | null
  n_3m: number
  mae3m_median: number | null
  mae3m_worst: number | null
  mae3m_share_10: number | null
  n_vix: number
  vix1m_median: number | null
  vix1m_mean: number | null
  vix_chg_median: number | null
  vix_lower_share: number | null
}

interface WnEpisode {
  set: SetId
  ep_id: number
  start: string
  end: string
  days: number
  spx: number
  vix: number | null
  k: number
  m_vix: boolean
  m_term: boolean
  m_trend: boolean
  m_dd: boolean
  f1w: number | null
  f1m: number | null
  f3m: number | null
  f6m: number | null
  mae3m: number | null
  current: boolean
}

export interface WhatNext {
  today: {
    date: string
    spx: number
    vix: number
    vix_pct: number
    vix_term: number
    vs200: number
    dd52: number
    d_vix: string
    d_term: string
    d_trend: string
    d_dd: string
  }
  dims: Record<DimKey, { label: string; buckets: Record<string, string> }>
  sets: { id: SetId; min_k: number; label: string; days: number; episodes: number; episodes_1m: number; first?: string; last?: string }[]
  horizons: { key: HKey; label: string; sessions: number }[]
  stats: WnStat[]
  risk: WnRisk[]
  episodes: WnEpisode[]
  hist: { set: SetId; h: HKey; lo: number; n: number }[]
  bins: Record<HKey, number>
  gap: number
  small_n: number
  backtest: { supported: boolean; config: Record<string, unknown> | null; partial: Record<string, unknown>; missing: string[]; reason: string | null }
  seconds: number
}

export interface OverviewData extends TabMeta {
  state: MarketData['state']
  indexes: MarketReturns[]
  vol: Record<string, MarketVolStat>
  breadth: { min_obs: number; today: MarketBreadthDay | null; median_tail: Col }
  tail: { date: string[]; spx: Col; vix: Col; vix_term: Col; vrp20: Col; r_10y: Col; slope_10y_2y: Col; vix_pct: Col }
  spx: { date: string[]; spx: Col }
  events: MarketData['events']
  next: WhatNext
  /** Cboe equity and SPX put/call stats, no history (optlab/market_cboe.py) */
  putcall?: CboePc
}

/* ------------------------------------------------------------------------------------- tab */

export default function Overview() {
  const q = useMarketTab<OverviewData>('overview')
  return (
    <TabBody q={q} skeleton={3}>
      {(m) => (
        <>
          <Summary m={m} />
          <Headlines m={m} />
          <WhatHappenedNext m={m} />
          <CreditLookup />
          <AboutNote>
            <p>
              Everything is computed in DuckDB on the stock-lake (READ_ONLY) at lake snapshot {m.snapshot}: returns, moving averages,
              realized vol and percentiles with window functions, rates with an ASOF join, IV-rank breadth with aggregates over
              lake.iv_rank_daily. Built in {m.seconds.toFixed(1)} s, cached for 15 minutes.
            </p>
          </AboutNote>
        </>
      )}
    </TabBody>
  )
}

/* ------------------------------------------------------------------------------------- summary band */

function last<T>(a: T[]): T | undefined {
  return a[a.length - 1]
}

function Summary({ m }: { m: OverviewData }) {
  const t = m.tail
  const scaled = (a: Col, s: number) => a.map((v) => (v === null ? null : v * s))
  const spx = m.indexes.find((r) => r.symbol === 'SPX')
  const vs = m.vol
  const bt = m.breadth.today
  const next = m.events[0]
  const tone = m.state.tone
  const r10 = last(t.r_10y)
  const s102 = last(t.slope_10y_2y)

  const tiles: { label: string; value: string; sub: React.ReactNode; spark: Col; color?: string; href: string }[] = [
    {
      label: 'S&P 500',
      value: num(spx?.last, 0),
      sub: (
        <>
          <span className={signClass(spx?.r1d)}>{spct(spx?.r1d)}</span> today · YTD{' '}
          <span className={signClass(spx?.ytd)}>{spct(spx?.ytd, 1)}</span>
        </>
      ),
      spark: t.spx,
      href: tabHref('equities'),
    },
    {
      label: 'VIX',
      value: num(vs.vix?.last),
      sub: `${Math.round((vs.vix?.pct_1y ?? 0) * 100)}th pct of 1Y · median ${num(vs.vix?.med_1y, 1)}`,
      spark: t.vix,
      color: 'var(--warn)',
      href: tabHref('volatility'),
    },
    {
      label: 'VIX / VIX3M',
      value: num(vs.vix_term?.last),
      sub: (vs.vix_term?.last ?? 0) >= 1 ? <span className="text-neg">Backwardation (stress)</span> : 'Contango (normal)',
      spark: t.vix_term,
      href: tabHref('volatility'),
    },
    {
      label: 'VIX − SPX 20d RV',
      value: `${(vs.vrp20?.last ?? 0) >= 0 ? '+' : ''}${num(vs.vrp20?.last, 1)} pts`,
      sub: `implied ${num(vs.vix?.last, 1)} vs realized ${num(vs.rv20?.last, 1)}`,
      spark: scaled(t.vrp20, 100),
      href: tabHref('volatility'),
    },
    {
      label: 'Median IV rank',
      value: bt ? `${Math.round(bt.median * 100)}` : '—',
      sub: bt ? `${pct(bt.share_hi, 0)} of names ≥ 80 · ${pct(bt.share_lo, 0)} ≤ 20` : 'no IV data',
      spark: m.breadth.median_tail,
      href: tabHref('options'),
    },
    {
      label: '10Y Treasury',
      value: pct(r10, 2),
      sub: `10Y − 2Y ${s102 !== null && s102 !== undefined ? `${s102 >= 0 ? '+' : ''}${(s102 * 100).toFixed(2)} pts` : '—'}`,
      spark: scaled(t.r_10y, 100),
      href: tabHref('events'),
    },
  ]

  return (
    <div className="flex flex-col gap-3">
      <Card className="overflow-hidden">
        <div className="relative px-4 py-4 sm:px-5">
          <div
            className={cx('absolute inset-y-0 left-0 w-1', tone === 'neg' ? 'bg-neg' : tone === 'warn' ? 'bg-warn' : 'bg-pos')}
            aria-hidden="true"
          />
          <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-2">
            <div className="min-w-0">
              <div className="text-[11px] font-medium tracking-wide text-faint uppercase">US market · as of {longDate(m.as_of)}</div>
              <h1 className="mt-1 text-xl leading-tight font-semibold tracking-tight text-fg sm:text-2xl">{m.state.headline}</h1>
              <p className="mt-1.5 max-w-3xl text-sm text-muted">{m.state.detail}</p>
            </div>
            {next && (
              <div className="shrink-0 rounded-lg border border-line bg-panel-2 px-3 py-2 text-xs">
                <div className="text-faint">Next scheduled release</div>
                <div className="mt-0.5 font-semibold text-fg">
                  {next.kind} · {shortDate(next.date)}
                  {next.time_et ? ` ${next.time_et} ET` : ''}
                </div>
                <div className="text-muted">
                  {next.sessions === 0 ? 'today' : `in ${next.sessions} session${next.sessions === 1 ? '' : 's'}`}
                </div>
              </div>
            )}
          </div>
        </div>
      </Card>
      <SectionTitle id="mk-ov-gauges" title="Gauges" pid="overview_summary" />
      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
        {tiles.map((x) => (
          <StatTile key={x.label} label={x.label} value={x.value} sub={x.sub} spark={x.spark} color={x.color} href={x.href} />
        ))}
      </div>
      <div className="-mt-1 text-[11px] text-faint">Sparklines: last 63 sessions (about 3 months). Tiles open their tab.</div>
    </div>
  )
}

/* ------------------------------------------------------------------------------------- headline row */

function Headlines({ m }: { m: OverviewData }) {
  const ix = (s: string) => m.indexes.find((r) => r.symbol === s)
  const vix = m.vol.vix
  const term = m.vol.vix_term
  const bt = m.breadth.today
  const ev = m.events[0]
  const eqPc = m.putcall?.products.find((x) => x.key === 'EQUITY')
  const spxPc = m.putcall?.products.find((x) => x.key === 'SPX')
  const items: { id: Parameters<typeof tabHref>[0]; label: string; text: React.ReactNode; soon?: boolean }[] = [
    {
      id: 'equities',
      label: 'Equities',
      text: (
        <>
          1M:{' '}
          {['SPX', 'NDX', 'RUT'].map((s, i) => (
            <span key={s}>
              {i > 0 && ' · '}
              {s} <span className={signClass(ix(s)?.r1m)}>{spct(ix(s)?.r1m, 1)}</span>
            </span>
          ))}
        </>
      ),
    },
    { id: 'breadth', label: 'Breadth', text: '% above 200-day, A/D line, new highs − lows' },
    {
      id: 'volatility',
      label: 'Volatility',
      text: (
        <>
          VIX {num(vix?.last, 1)} ({Math.round((vix?.pct_1y ?? 0) * 100)}th pct) ·{' '}
          {(term?.last ?? 0) >= 1 ? <span className="text-neg">backwardation</span> : 'contango'}
        </>
      ),
    },
    {
      id: 'options',
      label: 'Options',
      text: bt ? `Median IV rank ${Math.round(bt.median * 100)} · ${pct(bt.share_hi, 0)} of names ≥ 80` : 'IV-rank breadth',
    },
    {
      id: 'events',
      label: 'Rates & events',
      text: ev
        ? `Next: ${ev.kind} ${shortDate(ev.date)} (${ev.sessions === 0 ? 'today' : `${ev.sessions} session${ev.sessions === 1 ? '' : 's'}`})`
        : 'Treasury curve, macro calendar',
    },
    {
      id: 'sentiment',
      label: eqPc ? 'Sentiment · equity put/call (Cboe)' : 'Sentiment',
      text: eqPc ? (
        <span title={`Cboe equity-option put/call, 10-day average of daily ratios; percentile of ${eqPc.stats.n.toLocaleString()} sessions since ${eqPc.stats.since} (5-year: ${ordPct(eqPc.stats.pct_10d_5y)}); ${shortDate(eqPc.stats.date)}`}>
          {num(eqPc.stats.last_10d, 2)} 10-day · {ordPct(eqPc.stats.pct_10d)} pct since {eqPc.stats.since.slice(0, 4)} · today {num(eqPc.stats.last, 2)}
        </span>
      ) : (
        'Insider buying, analyst activity, news pulse'
      ),
    },
    ...(spxPc
      ? [
          {
            id: 'options' as const,
            label: 'SPX put/call (Cboe)',
            text: (
              <span title={`Cboe SPX + SPXW put/call, 10-day average of daily ratios; percentile of ${spxPc.stats.n.toLocaleString()} sessions since ${spxPc.stats.since} (5-year: ${ordPct(spxPc.stats.pct_10d_5y)}); ${shortDate(spxPc.stats.date)}`}>
                {num(spxPc.stats.last_10d, 2)} 10-day · {ordPct(spxPc.stats.pct_10d)} pct since {spxPc.stats.since.slice(0, 4)} · today {num(spxPc.stats.last, 2)}
              </span>
            ),
          },
        ]
      : []),
  ]
  return (
    <>
      <SectionTitle id="mk-ov-headlines" title="By tab" pid="overview_headlines" />
      <nav aria-label="Market headlines" className="grid grid-cols-1 gap-2 sm:grid-cols-2 xl:grid-cols-3">
        {items.map((x) => (
          <a
            key={x.label}
            href={tabHref(x.id)}
            className="group flex min-h-12 min-w-0 items-center gap-3 rounded-lg border border-line bg-panel px-3 py-2 transition-colors hover:border-line-strong"
          >
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-1.5 text-[11px] font-medium tracking-wide text-faint uppercase">
                {x.label}
                {x.soon && <span className="rounded-full border border-line px-1.5 text-[9px] normal-case">coming soon</span>}
              </div>
              <div className={cx('truncate text-[13px]', x.soon ? 'text-faint' : 'text-fg')}>{x.text}</div>
            </div>
            <span className="shrink-0 text-faint transition-transform group-hover:translate-x-0.5 group-hover:text-fg" aria-hidden="true">
              →
            </span>
          </a>
        ))}
      </nav>
    </>
  )
}

/* ------------------------------------------------------------------------------------- what happened next */

const DIM_ORDER: DimKey[] = ['vix', 'term', 'trend', 'dd']
const SET_SHORT: Record<SetId, string> = { all: 'All 4', three: '3 of 4', two: '2 of 4', base: 'All sessions' }

function todayValue(k: DimKey, t: WhatNext['today']) {
  if (k === 'vix') return `VIX ${num(t.vix, 1)}, ${Math.round(t.vix_pct * 100)}th pct`
  if (k === 'term') return `VIX/VIX3M ${num(t.vix_term, 2)}`
  if (k === 'trend') return `${spct(t.vs200, 1)} vs 200-day`
  return `${spct(t.dd52, 1)} from 52W high`
}

function WhatHappenedNext({ m }: { m: OverviewData }) {
  const w = m.next
  const [setId, setSetId] = useState<Exclude<SetId, 'base'>>('all')
  const [basis, setBasis] = useState<'episodes' | 'days'>('episodes')
  const [hz, setHz] = useState<HKey>('f1m')
  const set = w.sets.find((s) => s.id === setId)!
  const base = w.sets.find((s) => s.id === 'base')!
  const stat = (s: SetId, b: string, h: HKey) => w.stats.find((x) => x.set === s && x.basis === (s === 'base' ? 'days' : b) && x.h === h)
  const risk = (s: SetId, b: string) => w.risk.find((x) => x.set === s && x.basis === (s === 'base' ? 'days' : b))
  const n1m = stat(setId, 'episodes', 'f1m')?.n ?? 0
  const small = n1m < w.small_n
  const eps = useMemo(() => w.episodes.filter((e) => e.set === setId), [w, setId])
  const current = eps.find((e) => e.current)
  const t = w.today

  return (
    <>
      <SectionTitle
        id="mk-next"
        title="What happened next"
        pid="overview_next"
        sub={`Past sessions that looked like ${longDate(t.date)} on four gauges, and what the S&P 500 did afterwards. History since ${base.first ? shortDate(base.first) : '2001'}.`}
      />
      <Panel
        title={
          <span>
            Today's conditions <span className="font-normal text-faint">· {shortDate(t.date)}</span>
          </span>
        }
        right={<BacktestLink b={w.backtest} />}
        about={
          <>
            <p>
              Each S&amp;P 500 session since {base.first ? shortDate(base.first) : '2001'} gets four labels, computed in DuckDB on
              lake.market_regime_daily: VIX's percentile within its trailing 252 sessions (below 25, 25–75, 75–90, 90 or higher),
              VIX/VIX3M (below 1 contango, else backwardation; unknown before VIX3M starts in July 2006, so those sessions can match
              at most 3), the S&amp;P 500 vs its 200-session average, and its distance from the 252-session closing high (within 5%,
              5–10%, 10–20%, 20% or more).
            </p>
            <p>
              Consecutive matching sessions are one episode (gaps of up to {w.gap} sessions are bridged) and an episode is measured
              from its first day, so a long stretch of similar days counts once. Returns are S&amp;P 500 price returns (no dividends)
              over 5/21/63/126 sessions. "Worst drop" is the lowest close within the window vs the starting close (0 if it never
              closed below). Sessions too recent for a horizon are left out of that horizon's n. Past matches are not a forecast.
            </p>
          </>
        }
      >
        <div className="flex flex-col gap-4 px-4 pb-4">
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 xl:grid-cols-4">
            {DIM_ORDER.map((k) => (
              <div key={k} className="min-w-0 rounded-lg border border-line bg-panel-2 px-3 py-2">
                <div className="truncate text-[11px] font-medium tracking-wide text-faint uppercase">{w.dims[k].label}</div>
                <div className="mt-0.5 text-[13px] font-semibold text-fg">
                  {w.dims[k].buckets[(t as unknown as Record<string, string>)[`d_${k}`]] ?? '—'}
                </div>
                <div className="text-xs text-muted tabular-nums">{todayValue(k, t)}</div>
              </div>
            ))}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <div className="w-full sm:w-80">
              <Segmented<Exclude<SetId, 'base'>>
                label="How many conditions must match"
                size="sm"
                value={setId}
                onChange={setSetId}
                options={(['all', 'three', 'two'] as const).map((s) => ({
                  value: s,
                  label: `${SET_SHORT[s]} · ${w.sets.find((x) => x.id === s)?.episodes ?? 0}`,
                }))}
              />
            </div>
            <div className="w-full sm:w-52">
              <Segmented<'episodes' | 'days'>
                label="Count"
                size="sm"
                value={basis}
                onChange={setBasis}
                options={[
                  { value: 'episodes', label: 'Episodes' },
                  { value: 'days', label: 'All days' },
                ]}
              />
            </div>
          </div>

          <p className="text-[13px] text-muted">
            <b className="text-fg">{set.days.toLocaleString()}</b> matching sessions in{' '}
            <b className="text-fg">{set.episodes.toLocaleString()}</b> independent episode{set.episodes === 1 ? '' : 's'}
            {set.first ? ` (${shortDate(set.first)} – ${shortDate(set.last)})` : ''}.{' '}
            {current && (
              <>
                The current episode started {shortDate(current.start)} ({current.days} session{current.days === 1 ? '' : 's'}); it has no
                outcome yet.{' '}
              </>
            )}
            {basis === 'days' && <span className="text-warn">All-days counts overlap heavily: one long episode contributes many near-identical rows.</span>}
          </p>

          {small && (
            <Banner tone="warn">
              <b>Small sample: only {n1m} independent episode{n1m === 1 ? '' : 's'} with a 1-month outcome.</b> Read these numbers as a handful
              of anecdotes, not odds. The looser "3 of 4" or "2 of 4" match gives larger samples.
            </Banner>
          )}

          <ReturnsTable w={w} setId={setId} basis={basis} stat={stat} />
          <RiskTiles setId={setId} basis={basis} risk={risk} />

          <div className="grid gap-4 lg:grid-cols-2">
            <Timeline m={m} eps={eps} />
            <Distribution w={w} setId={setId} hz={hz} setHz={setHz} stat={stat} />
          </div>

          <details className="group">
            <summary className="inline-flex min-h-9 cursor-pointer list-none items-center gap-1 text-[13px] text-accent select-none hover:underline sm:min-h-7">
              <span className="transition-transform duration-150 group-open:rotate-90" aria-hidden="true">
                ▸
              </span>
              All {eps.length} episodes
            </summary>
            <EpisodeTable eps={eps} w={w} />
          </details>
        </div>
      </Panel>
    </>
  )
}

function BacktestLink({ b }: { b: WhatNext['backtest'] }) {
  const applyDraft = useStore((s) => s.applyDraft)
  if (b.supported && b.config) {
    return (
      <Button variant="primary" onClick={() => void applyDraft('options', b.config as never, null)} title="Open the options builder with these regime guard rails">
        Backtest this
      </Button>
    )
  }
  return (
    <div className="flex max-w-[20rem] flex-col items-end gap-0.5">
      <span title={b.reason ?? undefined}>
        <Button disabled aria-disabled="true" aria-describedby="wn-bt-why">
          Backtest this
        </Button>
      </span>
      <details id="wn-bt-why" className="text-right text-[11px] text-faint">
        <summary className="inline-flex min-h-7 cursor-pointer list-none items-center hover:text-fg">
          Not available: why?
        </summary>
        <div className="mt-1 text-left">
          The options builder's regime guard rails can't express {b.missing.length} of these conditions:
          <ul className="mt-0.5 list-disc pl-4">
            {b.missing.map((x) => (
              <li key={x}>{x}</li>
            ))}
          </ul>
        </div>
      </details>
    </div>
  )
}

function ReturnsTable({
  w,
  setId,
  basis,
  stat,
}: {
  w: WhatNext
  setId: SetId
  basis: string
  stat: (s: SetId, b: string, h: HKey) => WnStat | undefined
}) {
  const p = (v: number | null | undefined, d = 1) => spct(v ?? null, d)
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[620px] text-[13px]">
        <caption className="mb-1 text-left text-xs text-faint">
          S&amp;P 500 forward returns after the first day of each {basis === 'episodes' ? 'episode' : 'matching session'}, vs all sessions
        </caption>
        <thead>
          <tr className="border-b border-line text-xs text-faint">
            <th className="py-1.5 text-left font-medium">After</th>
            <th className="py-1.5 text-right font-medium">n</th>
            <th className="py-1.5 text-right font-medium">Median</th>
            <th className="py-1.5 text-right font-medium">Mean</th>
            <th className="py-1.5 text-right font-medium">% up</th>
            <th className="py-1.5 text-right font-medium">Worst</th>
            <th className="py-1.5 text-right font-medium">Best</th>
            <th className="border-l border-line py-1.5 pl-3 text-right font-medium">Base median</th>
            <th className="py-1.5 text-right font-medium">Base % up</th>
          </tr>
        </thead>
        <tbody>
          {w.horizons.map((h) => {
            const s = stat(setId, basis, h.key)
            const b = stat('base', 'days', h.key)
            const better = s?.median !== null && s?.median !== undefined && b?.median !== null && b?.median !== undefined ? s.median - b.median : null
            return (
              <tr key={h.key} className="border-b border-line/60 last:border-0">
                <td className="py-1.5 text-fg">
                  {h.label} <span className="text-[11px] text-faint">{h.sessions} sess.</span>
                </td>
                <td className={cx('py-1.5 text-right tabular-nums', (s?.n ?? 0) < w.small_n ? 'font-semibold text-warn' : 'text-muted')}>{s?.n ?? 0}</td>
                <td className={cx('py-1.5 text-right font-semibold tabular-nums', signClass(s?.median))} title={better === null ? undefined : `${spct(better, 2)} vs base`}>
                  {p(s?.median)}
                </td>
                <td className={cx('py-1.5 text-right tabular-nums', signClass(s?.mean))}>{p(s?.mean)}</td>
                <td className="py-1.5 text-right text-fg tabular-nums">{pct(s?.pct_pos, 0)}</td>
                <td className="py-1.5 text-right text-neg tabular-nums">{p(s?.worst)}</td>
                <td className="py-1.5 text-right text-pos tabular-nums">{p(s?.best)}</td>
                <td className="border-l border-line py-1.5 pl-3 text-right text-muted tabular-nums">{p(b?.median)}</td>
                <td className="py-1.5 text-right text-muted tabular-nums">{pct(b?.pct_pos, 0)}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

function RiskTiles({ setId, basis, risk }: { setId: SetId; basis: string; risk: (s: SetId, b: string) => WnRisk | undefined }) {
  const r = risk(setId, basis)
  const b = risk('base', 'days')
  return (
    <div className="grid grid-cols-2 gap-2 md:grid-cols-4">
      <MiniStat
        label="Worst drop within 1M"
        value={`${spct(r?.mae1m_median, 1)} median`}
        sub={`worst ${spct(r?.mae1m_worst, 1)} · base ${spct(b?.mae1m_median, 1)}`}
      />
      <MiniStat
        label="Worst drop within 3M"
        value={`${spct(r?.mae3m_median, 1)} median`}
        sub={`worst ${spct(r?.mae3m_worst, 1)} · base ${spct(b?.mae3m_median, 1)}`}
      />
      <MiniStat
        label="Fell 10%+ within 3M"
        value={pct(r?.mae3m_share_10, 0)}
        sub={`of ${r?.n_3m ?? 0} · base ${pct(b?.mae3m_share_10, 0)}`}
      />
      <MiniStat
        label="VIX 1M later"
        value={`${num(r?.vix1m_median, 1)} median`}
        sub={`change ${r?.vix_chg_median !== null && r?.vix_chg_median !== undefined ? `${r.vix_chg_median >= 0 ? '+' : ''}${num(r.vix_chg_median, 1)}` : '—'} pts · lower in ${pct(r?.vix_lower_share, 0)} · base ${num(b?.vix1m_median, 1)}`}
      />
    </div>
  )
}

function Timeline({ m, eps }: { m: OverviewData; eps: WnEpisode[] }) {
  const p = usePalette()
  const phone = useIsPhone()
  const option = useMemo(() => {
    const ax = timeAxes(p, phone, (v) => num(v, 0))
    const maxDays = Math.max(1, ...eps.map((e) => e.days))
    const color = (e: WnEpisode) => (e.current ? p.accent : e.f1m === null ? p.faint : e.f1m >= 0 ? p.pos : p.neg)
    const b = chartBase(p, phone, (v) => num(v, 0))
    return {
      ...b,
      ...ax,
      tooltip: {
        ...b.tooltip,
        trigger: 'item',
        valueFormatter: undefined,
        formatter: (x: { seriesIndex: number; dataIndex: number; value: [string, number] }) => {
          if (x.seriesIndex === 0) return `${x.value[0]}<br/>S&amp;P 500 <b>${num(x.value[1], 0)}</b>`
          const e = eps[x.dataIndex]
          return `<b>${e.start}</b>${e.end !== e.start ? ` – ${e.end}` : ''} · ${e.days} session${e.days === 1 ? '' : 's'}${e.current ? ' (current)' : ''}<br/>`
            + `S&amp;P 500 ${num(e.spx, 0)} · VIX ${num(e.vix, 1)}<br/>`
            + `1M ${spct(e.f1m, 1)} · 3M ${spct(e.f3m, 1)} · 6M ${spct(e.f6m, 1)}`
        },
      },
      legend: { show: false },
      series: [
        {
          name: 'S&P 500',
          type: 'line',
          data: m.spx.date.map((d, i) => [d, m.spx.spx[i]]),
          showSymbol: false,
          sampling: 'lttb',
          lineStyle: { width: 1.2, color: p.faint },
          itemStyle: { color: p.faint },
          emphasis: { disabled: true },
          z: 1,
        },
        {
          name: 'Episodes',
          type: 'scatter',
          data: eps.map((e) => ({ value: [e.start, e.spx], itemStyle: { color: color(e), borderColor: p.panel, borderWidth: 1 } })),
          symbolSize: (_: unknown, x: { dataIndex: number }) => 7 + 9 * Math.sqrt(eps[x.dataIndex].days / maxDays),
          z: 3,
        },
      ],
    }
  }, [m, eps, p, phone])
  return (
    <div className="min-w-0 rounded-lg border border-line">
      <div className="px-3 pt-2.5">
        <div className="text-[13px] font-semibold text-fg">Matching episodes on the S&amp;P 500</div>
        <div className="text-xs text-faint">
          Dot = an episode's first day (size = its length); <span className="text-pos">green</span>/<span className="text-neg">red</span> = up/down 1 month
          later, <span className="text-accent">blue</span> = current
        </div>
      </div>
      <div className="px-1 pb-2">
        <EChart option={option} height={phone ? 230 : 270} />
      </div>
    </div>
  )
}

function Distribution({
  w,
  setId,
  hz,
  setHz,
  stat,
}: {
  w: WhatNext
  setId: SetId
  hz: HKey
  setHz: (h: HKey) => void
  stat: (s: SetId, b: string, h: HKey) => WnStat | undefined
}) {
  const p = usePalette()
  const phone = useIsPhone()
  const width = w.bins[hz]
  const option = useMemo(() => {
    const mine = w.hist.filter((x) => x.set === setId && x.h === hz)
    const base = w.hist.filter((x) => x.set === 'base' && x.h === hz)
    const nm = mine.reduce((a, x) => a + x.n, 0) || 1
    const nb = base.reduce((a, x) => a + x.n, 0) || 1
    const key = (lo: number) => Math.round(lo / width)
    // x range: every matched bin, plus base bins inside its 1st-99th percentile
    let cum = 0
    const baseIn = base.filter((x) => {
      const lo = cum / nb
      cum += x.n
      return cum / nb >= 0.01 && lo <= 0.99
    })
    const ks = [...mine, ...baseIn].map((x) => key(x.lo))
    const k0 = Math.min(...ks)
    const k1 = Math.max(...ks)
    const cats: number[] = []
    for (let k = k0; k <= k1; k++) cats.push(k)
    const mMap = new Map(mine.map((x) => [key(x.lo), x.n / nm]))
    const bMap = new Map(base.map((x) => [key(x.lo), x.n / nb]))
    const label = (k: number) => `${k * width >= 0 ? '+' : ''}${Math.round(k * width * 100)}%`
    const b = chartBase(p, phone, (v) => pct(v, 0))
    return {
      ...b,
      tooltip: {
        ...b.tooltip,
        trigger: 'axis',
        valueFormatter: undefined,
        formatter: (ps: { dataIndex: number; seriesName: string; value: number; marker: string }[]) => {
          const k = cats[ps[0].dataIndex]
          const lo = k * width
          return `${spct(lo, 0)} to ${spct(lo + width, 0)}<br/>${ps.map((x) => `${x.marker}${x.seriesName} <b>${pct(x.value, 0)}</b>`).join('<br/>')}`
        },
      },
      grid: { left: 8, right: 8, top: 30, bottom: 8, containLabel: true },
      xAxis: catAxis(p, phone, cats.map(label), { axisLabel: { color: p.faint, hideOverlap: true } }),
      yAxis: { type: 'value', axisLine: { show: false }, axisTick: { show: false }, splitLine: { lineStyle: { color: p.grid } }, axisLabel: { color: p.faint, formatter: (v: number) => pct(v, 0) }, splitNumber: 3 },
      series: [
        {
          name: SET_SHORT[setId] === 'All 4' ? 'Matching episodes' : `Episodes (${SET_SHORT[setId]})`,
          type: 'bar',
          data: cats.map((k) => ({ value: mMap.get(k) ?? 0, itemStyle: { color: k < 0 ? p.neg : p.pos, opacity: 0.85, borderRadius: [3, 3, 0, 0] } })),
          barCategoryGap: '18%',
        },
        {
          name: 'All sessions',
          type: 'line',
          step: 'middle',
          data: cats.map((k) => bMap.get(k) ?? 0),
          showSymbol: false,
          lineStyle: { width: 1.5, color: p.bench },
          itemStyle: { color: p.bench },
        },
      ],
      legend: { ...b.legend, data: ['All sessions'] },
    }
  }, [w, setId, hz, p, phone, width])
  const s = stat(setId, 'episodes', hz)
  const bs = stat('base', 'days', hz)
  return (
    <div className="min-w-0 rounded-lg border border-line">
      <div className="flex flex-wrap items-start justify-between gap-2 px-3 pt-2.5">
        <div className="min-w-0">
          <div className="text-[13px] font-semibold text-fg">Distribution of forward returns</div>
          <div className="text-xs text-faint">
            Share of episodes per {Math.round(width * 100)}% bucket · median {spct(s?.median, 1)} (n {s?.n ?? 0}) vs all sessions{' '}
            {spct(bs?.median, 1)}
          </div>
        </div>
        <div className="w-52">
          <Segmented<HKey> label="Horizon" size="sm" value={hz} onChange={setHz} options={w.horizons.map((h) => ({ value: h.key, label: h.label }))} />
        </div>
      </div>
      <div className="px-1 pb-2">
        <EChart option={option} height={phone ? 220 : 270} />
      </div>
    </div>
  )
}

function EpisodeTable({ eps, w }: { eps: WnEpisode[]; w: WhatNext }) {
  const ret = (k: keyof WnEpisode): SortCol<WnEpisode> => ({
    key: k,
    label: k === 'f1m' ? '1M' : k === 'f3m' ? '3M' : k === 'f6m' ? '6M' : '1W',
    render: (e) => spct(e[k] as number | null, 1),
    cellClass: (e) => signClass(e[k] as number | null),
  })
  const cols: SortCol<WnEpisode>[] = [
    { key: 'start', label: 'Start', align: 'left', render: (e) => <span className={cx(e.current && 'font-semibold text-accent')}>{e.start}{e.current ? ' (now)' : ''}</span> },
    { key: 'days', label: 'Sessions' },
    { key: 'vix', label: 'VIX', render: (e) => num(e.vix, 1), wide: true },
    ret('f1w'),
    ret('f1m'),
    ret('f3m'),
    ret('f6m'),
    { key: 'mae3m', label: 'Worst 3M', render: (e) => spct(e.mae3m, 1), cellClass: () => 'text-muted', wide: true },
    {
      key: 'k',
      label: 'Matched',
      title: 'Conditions matched on the first day',
      wide: true,
      render: (e) => {
        const off = (['vix', 'term', 'trend', 'dd'] as DimKey[]).filter((d) => !e[`m_${d}` as keyof WnEpisode])
        return <span title={off.length ? `differs on: ${off.map((d) => w.dims[d].label).join(', ')}` : 'all four'}>{e.k}/4</span>
      },
      cellClass: () => 'text-muted',
    },
  ]
  return <SortTable rows={eps} cols={cols} rowKey={(e) => `${e.set}-${e.ep_id}`} initialSort="start" className="mt-2" />
}
