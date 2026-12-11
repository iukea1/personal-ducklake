/* Market tab "Ideas" (#/market/ideas, GET /api/market/ideas, optlab/market_ideas.py): one trade card per row of the
   holdings screener (lake.holdings_option_candidates), with study-backed risk flags, "similar setups" analog stats
   on real quote history (optlab/analogs.py) and a "Backtest this" button that loads the builder (store.applyDraft).
   Its own tab rather than a section of Options: the cards are a to-do list for the holdings, not market context. */
import { useMemo, useState } from 'react'
import { money, num, pct, shortDate } from '../../../lib/format'
import { useStore } from '../../../store'
import type { Config, PortfolioConfig } from '../../../types'
import { Banner, Button, Chip, cx } from '../../ui'
import { AboutNote, Panel, SectionTitle, type TabMeta, TabBody, useMarketTab } from '../kit'

interface Flag {
  kind: 'exdiv' | 'earnings' | 'earnings_move' | 'spread' | 'coverage'
  level: 'warn' | 'info'
  study: string | null
  status: 'validated' | 'context'
  text: string
}
interface Outcome {
  n: number
  keep50: number | null
  median: number | null
  p5: number | null
  loss?: number | null
}
export interface Analog {
  source: string
  label: string
  vix_bucket: string
  n: number
  first: string | null
  last: string | null
  expiry: Outcome
  managed: Outcome
}
interface Card {
  symbol: string
  kind: 'P' | 'C'
  structure: string
  target_dte: number
  target_delta: number
  contract: string
  expiration: string
  dte: number
  strike: number
  spot: number
  premium: number
  premium_source: string
  delta: number
  iv: number | null
  otm_pct: number | null
  yield_ann: number | null
  yield_on_strike_ann: number | null
  open_interest: number | null
  volume: number | null
  iv_rank: number | null
  quote: { date: string; bid: number; ask: number; mid: number; spread: number; spread_pct: number | null; iv: number | null; delta: number | null; feed: string } | null
  extrinsic: number
  exdiv: {
    ex_date: string
    amount: number
    source: 'declared' | 'projected'
    last_ex: string | null
    gap_days: number | null
    in_life: boolean
    pct_spot: number
    at_risk: boolean
    bucket?: string
    at_risk_holdout?: number
    at_risk_train?: number
  } | null
  earnings: {
    date: string
    source: string
    yahoo_next: string | null
    cadence_next: string | null
    last_8k: string | null
    gap_days: number | null
    in_life: boolean
  } | null
  /** the ticker's implied vs realized earnings history (lake.earnings_move, counted as earnings_move_stats) */
  earnings_move: EarningsMove | null
  flags: Flag[]
  analogs: Analog[] | null
  backtest: { mode: 'options' | 'portfolio'; options: Partial<Config>; portfolio: Partial<PortfolioConfig> | null }
}
interface EarningsMove {
  n: number
  /** whose rows: the card's symbol, or the issuer's other share class (GOOGL -> GOOG) */
  symbol: string
  implied: number | null
  realized: number | null
  /** median of realized / implied per event */
  ratio: number | null
  exceeded: number | null
  last: string | null
  enough: boolean
  moves_more_than_priced: boolean
}
interface Coverage {
  source: string
  first: string | null
  last: string | null
  sessions: number
  warnings: string[]
  ok: boolean
}
export interface IdeasData extends TabMeta {
  cards: Card[]
  holdings: string[]
  coverage: Record<string, Coverage>
  vix: number | null
  vix_date: string | null
  vix_bucket: string | null
  quote_date: string | null
  studies: Record<string, string>
  hist_min_n: number
  exdiv_buckets: { bucket: string; at_risk_holdout: number; at_risk_train: number }[]
  analog_rules: { delta_tol: number; dte_tol: number; manage_dte: number; vix_buckets: string[] }
}

const STUDY_URL = (s: string) => `https://github.com/iukea1/personal-ducklake/blob/main/research/${s}/README.md`

export function StudyLink({ study }: { study: string | null }) {
  if (!study) return null
  return (
    <a href={STUDY_URL(study)} target="_blank" rel="noreferrer" className="text-accent underline-offset-2 hover:underline">
      study
    </a>
  )
}

export function StatusBadge({ status }: { status: 'validated' | 'context' }) {
  return (
    <span
      className={cx(
        'inline-flex shrink-0 items-center rounded-full border px-1.5 py-px text-[10px] font-medium tracking-wide uppercase',
        status === 'validated' ? 'border-pos/50 bg-pos/10 text-pos' : 'border-line bg-panel-2 text-faint',
      )}
    >
      {status}
    </span>
  )
}

/** The analog block: one row per quote source. */
export function AnalogTable({ rows, compact }: { rows: Analog[]; compact?: boolean }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-[12px] tabular-nums">
        <thead>
          <tr className="text-faint">
            <th className="py-1 text-left font-medium">Source, VIX {rows[0]?.vix_bucket}</th>
            <th className="py-1 text-right font-medium">n</th>
            <th className="py-1 text-right font-medium" title="share that kept at least half the premium">kept ≥50%</th>
            <th className="py-1 text-right font-medium">median</th>
            <th className="py-1 text-right font-medium" title="5th percentile of P&L, % of premium">worst 5%</th>
          </tr>
        </thead>
        <tbody>
          {rows.flatMap((a) =>
            (['expiry', 'managed'] as const).map((k) => {
              const o = a[k]
              return (
                <tr key={a.source + k} className="border-t border-line/50">
                  <td className="py-1 pr-2 text-left text-muted">
                    {k === 'expiry' ? (compact ? a.label.replace(/ \(.*\)/, '') : a.label) : ''}
                    <span className="text-faint">{k === 'expiry' ? ' · to expiry' : ' · close at 21 DTE'}</span>
                  </td>
                  {o.n ? (
                    <>
                      <td className="py-1 text-right">{o.n}</td>
                      <td className="py-1 text-right">{pct(o.keep50, 0)}</td>
                      <td className={cx('py-1 text-right', (o.median ?? 0) < 0 && 'text-neg')}>{pct(o.median, 0)}</td>
                      <td className={cx('py-1 text-right', (o.p5 ?? 0) < 0 && 'text-neg')}>{pct(o.p5, 0)}</td>
                    </>
                  ) : (
                    <td colSpan={4} className="py-1 text-right text-faint">
                      {k === 'managed' ? 'no 21-DTE quote' : 'no match'}
                    </td>
                  )}
                </tr>
              )
            }),
          )}
        </tbody>
      </table>
    </div>
  )
}

async function backtestThis(c: Card) {
  const st = useStore.getState()
  if (c.backtest.mode === 'portfolio') await st.applyDraft('portfolio', c.backtest.options, c.backtest.portfolio)
  else await st.applyDraft('options', c.backtest.options, null)
  window.scrollTo({ top: 0 })
}

function TradeCard({ c }: { c: Card }) {
  const [busy, setBusy] = useState(false)
  const warn = c.flags.some((f) => f.level === 'warn')
  return (
    <article
      className={cx('flex min-w-0 flex-col gap-2.5 rounded-xl border bg-panel px-3.5 py-3', warn ? 'border-warn/60' : 'border-line')}
      aria-label={`${c.symbol} ${c.structure} ${c.contract}`}
    >
      <header className="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-0.5">
        <div className="min-w-0">
          <span className="text-base font-semibold text-fg">{c.symbol}</span>{' '}
          <span className="text-sm text-muted">{c.structure}</span>
        </div>
        <span className="text-[11px] text-faint">
          target {c.target_dte} DTE · {num(c.target_delta, 2)}Δ
        </span>
        <div className="w-full truncate font-mono text-[11px] text-faint">{c.contract}</div>
      </header>

      <dl className="grid grid-cols-3 gap-x-3 gap-y-1.5 text-[12px] tabular-nums">
        <div>
          <dt className="text-faint">Strike</dt>
          <dd className="text-fg">
            {money(c.strike, c.strike % 1 ? 2 : 0)} <span className="text-faint">({pct(c.otm_pct, 1)} OTM)</span>
          </dd>
        </div>
        <div>
          <dt className="text-faint">Expiry</dt>
          <dd className="text-fg">
            {shortDate(c.expiration)} <span className="text-faint">{c.dte}d</span>
          </dd>
        </div>
        <div>
          <dt className="text-faint">Delta · IV</dt>
          <dd className="text-fg">
            {num(c.delta, 2)} · {pct(c.iv, 0)}
          </dd>
        </div>
        <div>
          <dt className="text-faint">Premium</dt>
          <dd className="text-fg">
            {money(c.premium, 2)} <span className="text-faint">×100</span>
          </dd>
        </div>
        <div>
          <dt className="text-faint">Yield / yr</dt>
          <dd className="text-fg">{pct(c.yield_ann, 1)}</dd>
        </div>
        <div>
          <dt className="text-faint">Spot · OI</dt>
          <dd className="text-fg">
            {money(c.spot, 2)} · {c.open_interest?.toLocaleString() ?? '—'}
          </dd>
        </div>
      </dl>

      <div className="rounded-lg bg-panel-2 px-2.5 py-1.5 text-[12px]">
        {c.quote ? (
          <span className="tabular-nums">
            <span className="text-faint">Quote {shortDate(c.quote.date)}: </span>
            bid {money(c.quote.bid, 2)} / ask {money(c.quote.ask, 2)} · spread {money(c.quote.spread, 2)} ={' '}
            <span className={cx((c.quote.spread_pct ?? 0) >= 0.1 && 'text-warn')}>{pct(c.quote.spread_pct, 0)} of premium</span>
            <span className="text-faint"> ({c.quote.feed})</span>
          </span>
        ) : (
          <span className="text-muted">
            No snapshot quote for this contract: premium is the {c.premium_source}. Spread cost unknown.
          </span>
        )}
      </div>

      <ul className="flex flex-col gap-1 text-[12px]">
        {c.flags
          .filter((f) => f.kind !== 'spread' || !c.quote)
          .map((f, i) => (
            <li key={i} className="flex items-start gap-1.5">
              <span
                className={cx('mt-1 size-2 shrink-0 rounded-full', f.level === 'warn' ? 'bg-warn' : 'bg-line-strong')}
                aria-hidden="true"
              />
              <span className="min-w-0 text-muted">
                {f.text} <StatusBadge status={f.status} /> <StudyLink study={f.study} />
              </span>
            </li>
          ))}
        {c.kind === 'C' && c.exdiv && !c.exdiv.in_life && (
          <li className="text-faint">
            Next ex-dividend {c.exdiv.ex_date} ({c.exdiv.source}) is after expiry.
          </li>
        )}
        {c.kind === 'C' && c.exdiv?.in_life && c.exdiv.bucket && (
          <li className="text-faint">
            Study at-risk rate for dividends {c.exdiv.bucket} of spot: {pct(c.exdiv.at_risk_holdout, 1)} (non-S&P) /{' '}
            {pct(c.exdiv.at_risk_train, 1)} (S&P 500).
          </li>
        )}
        {c.earnings && !c.earnings.in_life && (
          <li className="text-faint">
            Next earnings {c.earnings.date} ({c.earnings.source}) after expiry.
          </li>
        )}
        {c.earnings && <EarningsHistLine c={c} />}
      </ul>

      <div>
        <div className="mb-0.5 text-[11px] font-medium tracking-wide text-faint uppercase">Similar setups</div>
        {c.analogs ? (
          <AnalogTable rows={c.analogs} compact />
        ) : (
          <p className="text-[12px] text-faint">No quote history for {c.symbol}: no analog (the lake has real option quotes only for SPX and SPY).</p>
        )}
      </div>

      <div className="mt-auto flex items-center justify-between gap-2 pt-1">
        <span className="text-[11px] text-faint">
          {c.backtest.mode === 'portfolio' ? 'Portfolio + covered-call overlay' : 'Options builder'}, {c.backtest.options.start}..
          {c.backtest.options.end}
        </span>
        <Button
          variant="primary"
          className="shrink-0 whitespace-nowrap"
          onClick={() => {
            setBusy(true)
            void backtestThis(c).finally(() => setBusy(false))
          }}
          disabled={busy}
        >
          Backtest this
        </Button>
      </div>
    </article>
  )
}

/** The quiet earnings-history line: always shown when the card has an earnings date, unless the flag above says it. */
function EarningsHistLine({ c }: { c: Card }) {
  const e = c.earnings_move
  if (!e) return <li className="text-faint">Earnings history: none in lake.earnings_move.</li>
  if (e.moves_more_than_priced && c.earnings?.in_life) return null
  const who = e.symbol === c.symbol ? '' : ` (${e.symbol})`
  if (!e.enough)
    return (
      <li className="text-faint">
        Earnings history{who}: n too small ({e.n} event{e.n === 1 ? '' : 's'}, 6 needed).
      </li>
    )
  return (
    <li className="text-faint">
      Earnings history{who}, {e.n} events: median realized / implied {num(e.ratio, 2)}×, exceeded {pct(e.exceeded, 0)}; median
      implied ±{pct(e.implied, 1)}, realized {pct(e.realized, 1)}.
      {e.moves_more_than_priced ? ' Moves more than priced (earnings after expiry; context, flag only).' : ''}
    </li>
  )
}

type KindF = 'all' | 'P' | 'C'

export default function Ideas() {
  const q = useMarketTab<IdeasData>('ideas')
  const [sym, setSym] = useState<string>('all')
  const [kind, setKind] = useState<KindF>('all')
  const [delta, setDelta] = useState<number | 'all'>(0.3)
  const [flagged, setFlagged] = useState(false)
  return (
    <TabBody q={q} skeleton={3}>
      {(m) => <IdeasBody m={m} f={{ sym, setSym, kind, setKind, delta, setDelta, flagged, setFlagged }} />}
    </TabBody>
  )
}

function IdeasBody({
  m,
  f,
}: {
  m: IdeasData
  f: {
    sym: string
    setSym: (s: string) => void
    kind: KindF
    setKind: (k: KindF) => void
    delta: number | 'all'
    setDelta: (d: number | 'all') => void
    flagged: boolean
    setFlagged: (b: boolean) => void
  }
}) {
  const deltas = useMemo(() => [...new Set(m.cards.map((c) => c.target_delta))].sort(), [m.cards])
  const shown = m.cards.filter(
    (c) =>
      (f.sym === 'all' || c.symbol === f.sym) &&
      (f.kind === 'all' || c.kind === f.kind) &&
      (f.delta === 'all' || c.target_delta === f.delta) &&
      (!f.flagged || c.flags.some((x) => x.level === 'warn' || x.kind === 'earnings' || x.kind === 'earnings_move' || x.kind === 'exdiv')),
  )
  const covBad = Object.entries(m.coverage).filter(([, c]) => !c.ok)
  if (!m.cards.length) return <Banner tone="info">The holdings screener has no rows yet (lake.holdings_option_candidates).</Banner>
  return (
    <>
      <SectionTitle
        id="mk-ideas"
        pid="ideas_cards"
        title="Trade ideas on your holdings"
        sub={
          <>
            Screener as of {m.as_of} · VIX {num(m.vix, 1)} ({m.vix_bucket}) on {m.vix_date} · quotes{' '}
            {m.quote_date ? `from the ${m.quote_date} snapshot where one exists` : 'none for these contracts yet (bar closes shown)'}
          </>
        }
      />
      <div className="flex flex-col gap-2">
        <div className="no-scrollbar -mx-3 flex gap-1.5 overflow-x-auto px-3 sm:mx-0 sm:flex-wrap sm:px-0">
          {['all', ...m.holdings].map((s) => (
            <Chip key={s} active={f.sym === s} onClick={() => f.setSym(s)}>
              {s === 'all' ? 'All holdings' : s}
            </Chip>
          ))}
        </div>
        <div className="no-scrollbar -mx-3 flex gap-1.5 overflow-x-auto px-3 sm:mx-0 sm:flex-wrap sm:px-0">
          {(['all', 'P', 'C'] as KindF[]).map((k) => (
            <Chip key={k} active={f.kind === k} onClick={() => f.setKind(k)}>
              {k === 'all' ? 'Puts and calls' : k === 'P' ? 'Short puts' : 'Covered calls'}
            </Chip>
          ))}
          <span className="mx-1 self-center text-line-strong">|</span>
          {(['all', ...deltas] as (number | 'all')[]).map((d) => (
            <Chip key={String(d)} active={f.delta === d} onClick={() => f.setDelta(d)}>
              {d === 'all' ? 'Any delta' : `${num(d, 2)}Δ`}
            </Chip>
          ))}
          <span className="mx-1 self-center text-line-strong">|</span>
          <Chip active={f.flagged} onClick={() => f.setFlagged(!f.flagged)}>
            Flagged only
          </Chip>
        </div>
      </div>
      {covBad.length > 0 && (
        <Banner tone="warn">
          Thin option data: {covBad.map(([s, c]) => `${s}: ${c.warnings[0]}`).join(' ')}
        </Banner>
      )}
      <div className="text-xs text-faint">
        {shown.length} of {m.cards.length} cards
      </div>
      <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
        {shown.map((c) => (
          <TradeCard key={c.contract} c={c} />
        ))}
      </div>
      <Panel title="How to read a card" sub="Sources, rules and what each flag is based on">
        <AboutNote className="px-4 pb-3">
          <p>
            Rows: lake.holdings_option_candidates (the screener: per holding, short puts and covered calls near 30 and 45 DTE at
            0.15 / 0.20 / 0.30 delta). Premium = the option bar close (last trade) on the screener date. Quote = the contract's newest
            Alpaca indicative snapshot (lake.options_eod): every SPY/SPX expiry 0-60 days, but only next Friday's expiry for the 8
            stocks, so most stock cards show the bar close.
          </p>
          <p>
            Ex-dividend (<StudyLink study="exdiv_assignment" />, verdict act): covered calls whose life spans the next ex-date (declared,
            else projected from the last 8 payments) are flagged when the dividend ≥ the call's current extrinsic value or ≥ 0.5% of
            spot. At-risk rates by dividend / spot from the study: {m.exdiv_buckets.map((b) => `${b.bucket} ${pct(b.at_risk_holdout, 1)} / ${pct(b.at_risk_train, 1)}`).join(', ')} (non-S&P / S&P 500).
          </p>
          <p>
            Earnings (<StudyLink study="earnings_in_life" />, verdict flag only): Yahoo's calendar date when it has one, else the last
            8-K Item 2.02 release plus the median gap of the last 8.
          </p>
          <p>
            Earnings history: lake.earnings_move per release (2024-02 on), counted as lake.earnings_move_stats counts it (a straddle
            expiring at most 7 days after the reaction session): implied = ATM straddle / spot on the session before the reaction,
            realized = the reaction session's |move|; the ratio is the median of realized / implied per event. "Moves more than
            priced" = at least {m.hist_min_n} events and that median above 1. With earnings inside the option's life it is a flag (the
            short option holds the event); it is context, not a trigger: the earnings_in_life study found no reason to skip those
            expiries. Fewer than {m.hist_min_n} events: n too small. Option prices are last trades, not quotes. A share class
            without its own rows reads the issuer's other class (GOOGL from GOOG).
          </p>
          <p>
            Similar setups: short options on real quotes, sold at the bid on the first session of each week, same kind, |delta| ±
            {m.analog_rules.delta_tol}, DTE ±{m.analog_rules.dte_tol}, VIX in today's bucket ({m.analog_rules.vix_buckets.join(', ')});
            one contract per week. "To expiry" settles at intrinsic; "close at 21 DTE" buys back at the ask. P&L as % of the premium.
            SPX quotes are OptionsDX 2010-2023 (aggregates only), SPY quotes DoltHub 2019- (thin chains, so 21-DTE exits are rarely
            quoted). Context, not a forecast.
          </p>
          <p>
            Backtest this: short puts open the options builder; covered calls open the portfolio builder (100% the holding,
            dividends to cash, five round lots of capital) with a covered-call overlay. Window: the first option-bar session to the
            screener date; the run shows a coverage warning where the data is thin.
          </p>
        </AboutNote>
      </Panel>
    </>
  )
}
