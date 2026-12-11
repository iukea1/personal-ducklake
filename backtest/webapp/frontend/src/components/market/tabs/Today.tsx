/* Market tab "Today" (#/market/today, the default Market tab; GET /api/market/today, optlab/market_today.py): a
   one-screen brief of the newest session. Regime gauges with 2010+ percentiles, the round-3 SPX put study's outcome
   for today's VIX bucket, what changed (unusual option volume, new insider cluster buys, holdings' earnings and
   ex-dividend dates in the next 14 days) and the Signals box (optlab/signals.py registry). Context, not signals:
   only rows marked `validated` come from a study whose verdict says act. */
import { kmoney, money, num, pct, shortDate, spct } from '../../../lib/format'
import { Banner, cx } from '../../ui'
import { AboutNote, type CboePc, MiniStat, ordPct, Panel, SectionTitle, type SortCol, SortTable, StatTile, type TabMeta, TabBody, useMarketTab } from '../kit'
import { type Analog, AnalogTable, StatusBadge } from './Ideas'

interface Gauge {
  value: number | null
  prev: number | null
  pct: number | null
  median: number | null
}
interface UnusualRow {
  ticker: string
  vol: number
  avg20: number
  mult: number
  call_share: number | null
  r1d: number | null
  iv_rank: number | null
  type: string | null
}
interface ClusterRow {
  issuer_cik: string
  symbol: string | null
  formed: string
  insiders: number
  usd: number
  first_buy: string
  last_buy: string
  roles: string
  officers: number
  directors: number
  plan_days: number
  plan_blank: number
  names: string[]
}
interface SignalEntry {
  name: string
  status: 'validated' | 'context'
  note: string
  study: string | null
  study_url: string | null
  rows: { symbol: string; text: string }[]
  error: string | null
}
export interface TodayData extends TabMeta {
  as_of_sources: Record<string, string | null>
  regime: {
    date: string
    since: string
    n: number
    vix: Gauge & { bucket: string | null }
    term: Gauge & { vix3m: number | null }
    /** Cboe equity and SPX put/call stats (optlab/market_cboe.py): context only */
    putcall?: CboePc
    skew: (Gauge & { date: string; pct_spy_only: number | null; pct_spx_2010_2023: number | null; today_source: string; history: string; spx_first: string; spx_last: string; spy_first: string; n: number }) | { error: string } | Record<string, never>
  }
  study: {
    vix: number | null
    bucket: string | null
    study_url: string
    runs: { run: string; label: string; n: number; n_all: number; win: number | null; median: number | null; p5: number | null }[]
    text: string | null
    analog: Analog[] | null
  }
  changes: {
    unusual: { date: string | null; rows: UnusualRow[]; rule: string }
    insiders: { data_end: string | null; rows: ClusterRow[]; rule: string; sessions: number }
    earnings: { symbol: string; date: string; source: string; yahoo_next: string | null; cadence_next: string | null }[]
    exdiv: { symbol: string; ex_date: string; amount: number; source: string }[]
    window_days: number
    window_from: string | null
    holdings: string[]
  }
  signals: SignalEntry[]
}

const ord = (p: number | null) => (p === null || p === undefined ? '—' : `${Math.round(p * 100)}th pct`)

const UNUSUAL_COLS: SortCol<UnusualRow>[] = [
  { key: 'ticker', label: 'Ticker', align: 'left', render: (r) => <span className="font-medium">{r.ticker}</span> },
  { key: 'vol', label: 'Contracts', render: (r) => r.vol.toLocaleString() },
  { key: 'mult', label: '× avg', render: (r) => `${num(r.mult, 1)}×` },
  { key: 'call_share', label: 'Calls', render: (r) => pct(r.call_share, 0), wide: true },
  { key: 'r1d', label: 'Stock 1d', render: (r) => spct(r.r1d, 1), cellClass: (r) => ((r.r1d ?? 0) < 0 ? 'text-neg' : (r.r1d ?? 0) > 0 ? 'text-pos' : undefined) },
  { key: 'iv_rank', label: 'IV rank', render: (r) => pct(r.iv_rank, 0), wide: true },
]

const CLUSTER_COLS: SortCol<ClusterRow>[] = [
  { key: 'symbol', label: 'Ticker', align: 'left', render: (r) => <span className="font-medium">{r.symbol ?? `CIK ${r.issuer_cik}`}</span> },
  { key: 'insiders', label: 'Insiders' },
  { key: 'usd', label: 'Bought', render: (r) => kmoney(r.usd) },
  { key: 'roles', label: 'Roles', align: 'left', render: (r) => <span className="text-muted">{r.roles}</span>, sortable: false },
  {
    key: 'plan_days',
    label: '10b5-1',
    title: 'insider-days whose filing ticked the Rule 10b5-1 box (pre-planned)',
    render: (r) => (r.plan_days ? `${r.plan_days} planned` : r.plan_blank ? 'blank' : 'no'),
    wide: true,
  },
  { key: 'formed', label: 'Formed', render: (r) => shortDate(r.formed) },
]

export default function Today() {
  const q = useMarketTab<TodayData>('today')
  return <TabBody q={q} skeleton={3}>{(m) => <TodayBody m={m} />}</TabBody>
}

function TodayBody({ m }: { m: TodayData }) {
  const rg = m.regime
  const sk = rg.skew && 'value' in rg.skew ? rg.skew : null
  const ch = m.changes
  return (
    <>
      <div className="flex flex-col gap-1">
        <h2 className="text-lg font-semibold text-fg">Today: {m.as_of}</h2>
        <p className="text-xs text-faint">
          As of: {Object.entries(m.as_of_sources).map(([k, v]) => `${k} ${v ?? '—'}`).join(' · ')}
        </p>
      </div>

      <SectionTitle id="mk-today-regime" title="Regime" pid="today_regime" sub={`Percentiles against every session since ${rg.since} (${rg.n.toLocaleString()} sessions)`} />
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
        <StatTile
          label="VIX"
          value={num(rg.vix.value, 2)}
          sub={`${ord(rg.vix.pct)} since 2010 · median ${num(rg.vix.median, 1)} · prev ${num(rg.vix.prev, 2)} · bucket ${rg.vix.bucket}`}
        />
        <StatTile
          label="VIX / VIX3M"
          value={num(rg.term.value, 3)}
          sub={`${ord(rg.term.pct)} · ${(rg.term.value ?? 0) >= 1 ? 'backwardation' : 'contango'} · VIX3M ${num(rg.term.vix3m, 2)} · median ${num(rg.term.median, 3)}`}
        />
        {sk ? (
          <StatTile
            label="30-day put skew (25Δ put − call IV)"
            value={`${num((sk.value ?? 0) * 100, 1)} pts`}
            sub={`${ord(sk.pct)} of SPX 2010-23 + SPY 2024- · SPY-only ${ord(sk.pct_spy_only)} · ${sk.date}`}
          />
        ) : (
          <StatTile label="30-day put skew" value="—" sub={rg.skew && 'error' in rg.skew ? `unavailable: ${rg.skew.error}` : 'no SPY skew rows'} />
        )}
      </div>
      {!!rg.putcall?.products.length && (
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          {rg.putcall.products.map((x) => (
            <StatTile
              key={x.key}
              label={`${x.key === 'EQUITY' ? 'Equity' : 'SPX'} put/call, 10-day (Cboe)`}
              value={num(x.stats.last_10d, 2)}
              sub={`${ordPct(x.stats.pct_10d)} pct since ${x.stats.since.slice(0, 4)} · 5y ${ordPct(x.stats.pct_10d_5y)} · today ${num(x.stats.last, 2)} (${ordPct(x.stats.pct)} pct) · ${x.stats.date} · context`}
            />
          ))}
        </div>
      )}

      <Panel
        title={<>SPX 16Δ ~45-DTE short put in VIX {m.study.bucket}</>}
        sub="What the round-3 real-quote study saw when it entered at today's VIX level"
        pid="today_study"
        about={
          <>
            <p>
              research/spx_put_real_quotes/trades.csv: HOLDOUT 2018-2023, 16-delta SPX puts near 45 DTE on OptionsDX bid/ask (sell
              at the bid, buy back at the ask), entries bucketed by VIX at entry. P&L as % of the premium received. The study's
              verdict: don't plan on $10k/month at $1M (a March-2020 month nearly wipes out the year).
            </p>
            <p>
              Recomputed from quotes: optlab/analogs.py on SPX 2010-2023 (|delta| 0.16 ± 0.03, 45 ± 7 DTE, same VIX bucket, one
              contract per week).
            </p>
          </>
        }
      >
        <div className="flex flex-col gap-3 px-4 pb-3">
          {m.study.text ? <p className="text-sm text-fg">{m.study.text}.</p> : <p className="text-sm text-faint">Study trades not found.</p>}
          {m.study.runs.length > 0 && (
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-4">
              {m.study.runs.map((r) => (
                <MiniStat key={r.run} label={r.label} value={`${pct(r.win, 0)} won`} sub={`n ${r.n} · median ${pct(r.median, 0)} · worst 5% ${pct(r.p5, 0)}`} />
              ))}
            </div>
          )}
          {m.study.analog && <AnalogTable rows={m.study.analog} />}
        </div>
      </Panel>

      <SectionTitle id="mk-today-signals" title="Signals" sub="Each line names its study. Only validated rows come from a study whose verdict says act." />
      <Panel title="Signals and context" sub="Registry: optlab/signals.py" pid="today_signals">
        <ul className="flex flex-col divide-y divide-line/60 px-4 pb-3">
          {m.signals.map((s) => (
            <li key={s.name} className="flex flex-col gap-1 py-2">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-sm font-medium text-fg">{s.name}</span>
                <StatusBadge status={s.status} />
                {s.study_url && (
                  <a href={s.study_url} target="_blank" rel="noreferrer" className="text-xs text-accent hover:underline">
                    study
                  </a>
                )}
                <span className="text-xs text-faint">{s.rows.length ? `${s.rows.length} today` : 'nothing today'}</span>
              </div>
              <div className="text-xs text-faint">{s.note}</div>
              {s.error && <div className="text-xs text-neg">Failed: {s.error}</div>}
              {s.rows.length > 0 && (
                <ul className="flex flex-col gap-0.5 text-[12px]">
                  {s.rows.slice(0, 6).map((r, i) => (
                    <li key={i} className={cx('text-muted', s.status === 'validated' && 'text-fg')}>
                      <span className="font-medium text-fg">{r.symbol}</span> {r.text}
                    </li>
                  ))}
                  {s.rows.length > 6 && <li className="text-faint">+{s.rows.length - 6} more</li>}
                </ul>
              )}
            </li>
          ))}
        </ul>
      </Panel>

      <SectionTitle id="mk-today-changes" title="Changes" sub="Since the previous session, and the holdings' next 14 days" />
      <div className="grid gap-4 lg:grid-cols-2">
        <Panel title="Unusual option volume" pid="today_unusual" sub={`${ch.unusual.date ?? '—'} · ${ch.unusual.rule}`} about={<>lake.option_volume_daily, the Options tab's rule (top 10 by multiple). Activity, not direction.</>}>
          <div className="px-3 pb-2">
            {ch.unusual.rows.length ? (
              <SortTable rows={ch.unusual.rows} cols={UNUSUAL_COLS} rowKey={(r) => r.ticker} initialSort="mult" />
            ) : (
              <p className="px-1 text-sm text-faint">No ticker met the rule on the newest session.</p>
            )}
          </div>
        </Panel>
        <Panel
          title="New insider cluster buys"
          pid="today_insiders"
          sub={`Formed in the ${ch.insiders.sessions} sessions to ${ch.insiders.data_end ?? '—'} (SEC data end)`}
          about={
            <>
              lake.insider_activity_roles: {ch.insiders.rule}. Roles from each buyer's Form 4 boxes; 10b5-1 = the filing ticked the
              pre-planned-trade box (blank before 2023-04 or when left empty). SEC's Form 345 files arrive quarterly, so the window
              ends at the last complete day, not today. The insider-cluster study found no tradable edge at this latency.
            </>
          }
        >
          <div className="px-3 pb-2">
            {ch.insiders.data_end && ch.insiders.data_end < (m.as_of ?? '') && (
              <p className="px-1 pb-1 text-xs text-warn">Insider filings are complete only to {ch.insiders.data_end}.</p>
            )}
            {ch.insiders.rows.length ? (
              <SortTable rows={ch.insiders.rows} cols={CLUSTER_COLS} rowKey={(r) => r.issuer_cik + r.formed} initialSort="usd" />
            ) : (
              <p className="px-1 text-sm text-faint">No new cluster in that window.</p>
            )}
          </div>
        </Panel>
        <Panel title="Holdings: earnings in the next 14 days" pid="today_earnings" sub={`After ${ch.window_from ?? '—'} · holdings ${ch.holdings.join(', ')}`}>
          <div className="px-4 pb-3 text-sm">
            {ch.earnings.length ? (
              <ul className="flex flex-col gap-1">
                {ch.earnings.map((e) => (
                  <li key={e.symbol}>
                    <span className="font-medium">{e.symbol}</span> {e.date} <span className="text-faint">({e.source})</span>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="text-faint">None. Next: see the Ideas cards (Yahoo date, else the 8-K cadence).</p>
            )}
          </div>
        </Panel>
        <Panel title="Holdings: ex-dividend in the next 14 days" pid="today_exdiv" sub="Declared, else projected from the last 8 payments">
          <div className="px-4 pb-3 text-sm">
            {ch.exdiv.length ? (
              <ul className="flex flex-col gap-1">
                {ch.exdiv.map((e) => (
                  <li key={e.symbol}>
                    <span className="font-medium">{e.symbol}</span> {e.ex_date} {money(e.amount, 2)}{' '}
                    <span className="text-faint">({e.source})</span>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="text-faint">None.</p>
            )}
          </div>
        </Panel>
      </div>
      {!m.signals.length && <Banner tone="info">No signals registered.</Banner>}
      <AboutNote>
        <p>
          Regime: lake.market_regime_daily (VIX, VIX3M) since 2010. Skew: SPX quotes (OptionsDX) 2010-2023, then SPY trades
          (lake.spy_skew_daily) from 2024; today's value is SPY's, so its percentile mixes two sources (labelled). Put/call: Cboe's
          published equity-option and SPX + SPXW volume ratios (lake.cboe_put_call_daily), 10-day mean of daily ratios; percentiles
          against each product's own history (equity since 2003, SPX since 2010; 5y = the last 1,260 sessions), not the 2010+ window
          above. No study here tests put/call as a trigger. All of this is context; the Signals box says which lines a study backs.
        </p>
      </AboutNote>
    </>
  )
}
