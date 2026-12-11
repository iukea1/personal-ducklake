/* Market Overview section "Credit risk vs option volatility" (GET /api/credit/{symbol}, optlab/market_credit.py):
   type a stock, see its balance-sheet default risk (SEC XBRL debt, coverage, Altman Z'', Merton default
   probability), what its options price (iv30, put skew, the 1-year tail) and how market leverage and option
   volatility moved together since 2024. Definitions as in research/ai_infra_credit. */
import { useEffect, useMemo, useRef, useState } from 'react'
import { ApiError, req } from '../../../api'
import { num, pct } from '../../../lib/format'
import { EChart, useIsPhone, usePalette } from '../../EChart'
import { SymbolSearch } from '../../portfolio/SymbolSearch'
import { Banner, Button, cx, Skeleton, Spinner } from '../../ui'
import {
  chartBase, firstIndex, line, MiniStat, Panel, pairs, RangeSel, rangeStart, SectionTitle, timeAxes, tipFmt,
  useRange,
} from '../kit'

/* ------------------------------------------------------------------------------------- payload */

type Col = (number | null)[]
type Flag = 'high' | 'elevated' | 'low'

interface CreditSnap {
  period_end: string
  known: string
  stale: boolean
  debt: number | null
  debt_style: string | null
  debt_asof: string | null
  cash: number | null
  net_debt: number | null
  due_12m: number | null
  due_cash: number | null
  op_lease: number | null
  ebitda: number | null
  interest: number | null
  nd_ebitda: number | null
  coverage: number | null
  z2: number | null
  fcf: number | null
  rev_growth: number | null
  flow_days: number | null
  market_cap: number | null
  dd_iv: number | null
  pd_iv: number | null
  pd_rv: number | null
  leverage: number | null
  flag: Flag
  hits: ('pd' | 'z2' | 'coverage' | 'leverage')[]
  n_203: number
}

interface OptSnap {
  as_of: string | null
  iv30: number | null
  iv_rank: number | null
  skew30: number | null
  tail_haz: number | null
  tail_dte: number | null
  tail_k: number | null
  pc20: number | null
  pc_med: number | null
  rv252: number | null
}

interface Pair {
  key: 'iv30' | 'skew30'
  label: string
  level_rho: number | null
  level_n: number
  change_rho: number | null
  change_n: number
}

export interface CreditData {
  symbol: string
  name: string | null
  cik: string | null
  sector: string | null
  industry: string | null
  as_of: string
  r_1y: number
  credit: CreditSnap | null
  options: OptSnap
  notes: string[]
  series: { date: string[]; leverage: Col; iv30: Col; skew30: Col; pd_iv: Col; debt: Col; market_cap: Col }
  comovement: { pairs: Pair[]; rolling: { iv30: Col; skew30: Col } } | null
  quarters: { period_end: string; known: string; debt: number | null; cash: number | null; nd_ebitda: number | null;
              coverage: number | null; z2: number | null; rev_growth: number | null }[]
  debt_events: { date: string; items: string; url: string }[]
  seconds: number
}

const credit = (symbol: string, signal?: AbortSignal) =>
  req<CreditData>('GET', `/api/credit/${encodeURIComponent(symbol)}`, undefined, signal)

const QUICK = ['CRWV', 'ORCL', 'IREN', 'TLN', 'NVDA', 'MSFT']
const WORST = 999

/* ------------------------------------------------------------------------------------- formatters */

function bn(x: number | null | undefined): string {
  if (x === null || x === undefined || !Number.isFinite(x)) return '—'
  const a = Math.abs(x)
  const s = a >= 9.995e8 ? `${(a / 1e9).toFixed(a >= 1e11 ? 0 : 1)}B` : a >= 1e6 ? `${(a / 1e6).toFixed(0)}M` : `${a.toFixed(0)}`
  return `${x < 0 ? '-' : ''}$${s}`
}

function times(x: number | null | undefined): string {
  if (x === null || x === undefined || !Number.isFinite(x)) return '—'
  if (x >= WORST) return '∞'
  if (x <= -WORST) return '−∞'
  if (x < 0 && x > -1.0001 && x < -0.9999) return 'net cash'
  return `${num(x, 1)}x`
}

function rho(x: number | null | undefined): string {
  return x === null || x === undefined ? '—' : `${x > 0 ? '+' : ''}${num(x, 2)}`
}

function strength(x: number | null): string {
  if (x === null) return 'not enough data'
  const a = Math.abs(x)
  const s = a < 0.1 ? 'no' : a < 0.3 ? 'a weak' : a < 0.5 ? 'a moderate' : 'a strong'
  return a < 0.1 ? 'no clear link' : `${s} ${x > 0 ? 'positive' : 'negative'} link`
}

const FLAG_TEXT: Record<Flag, string> = {
  high: 'High default risk',
  elevated: 'Elevated',
  low: 'Low default risk',
}
const HIT_TEXT: Record<string, string> = {
  pd: 'Merton PD > 2%',
  z2: "Z'' < 1.1 (distress zone)",
  coverage: 'EBITDA < 2x interest',
  leverage: 'net debt > 5x EBITDA',
}

/* ------------------------------------------------------------------------------------- section */

export function CreditLookup() {
  const [symbol, setSymbol] = useState<string | null>(null)
  const [d, setD] = useState<CreditData | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const ctl = useRef<AbortController | null>(null)

  useEffect(() => {
    if (!symbol) return
    ctl.current?.abort()
    const c = new AbortController()
    ctl.current = c
    setLoading(true)
    setErr(null)
    credit(symbol, c.signal)
      .then((r) => {
        if (!c.signal.aborted) setD(r)
      })
      .catch((e) => {
        if (c.signal.aborted || (e as Error).name === 'AbortError') return
        setD(null)
        setErr(e instanceof ApiError ? e.message : 'Could not load this stock.')
      })
      .finally(() => {
        if (!c.signal.aborted) setLoading(false)
      })
    return () => c.abort()
  }, [symbol])

  return (
    <>
      <SectionTitle
        id="credit"
        title="Credit risk vs option volatility"
        sub="Type a stock: its balance-sheet default risk from SEC filings, what its options price, and how the two moved together."
      />
      <Panel
        title="Look up a stock"
        sub="Any ticker or company name. Works best for companies that file with the SEC in US GAAP."
        about={<About />}
      >
        <div className="space-y-2 px-4 pb-3">
          <div className="max-w-md">
            <SymbolSearch label="Look up credit risk" placeholder="CoreWeave, CRWV, Oracle…" onPick={(s) => setSymbol(s.symbol)} />
          </div>
          <div className="flex flex-wrap items-center gap-1.5 text-xs text-faint">
            <span>Try</span>
            {QUICK.map((s) => (
              <Button key={s} variant={s === symbol ? 'primary' : 'subtle'} className="min-h-8 px-2 text-xs sm:min-h-7" onClick={() => setSymbol(s)}>
                {s}
              </Button>
            ))}
            {loading && (
              <span className="inline-flex items-center gap-1.5 pl-1 text-muted">
                <Spinner className="size-3.5" /> Loading {symbol}… (first look-up of a stock takes a few seconds)
              </span>
            )}
          </div>
          {err && <Banner tone="error">{err}</Banner>}
        </div>
      </Panel>
      {loading && !d && <Skeleton className="h-64 rounded-xl" />}
      {d && (
        <div className={cx('space-y-4 transition-opacity', loading && 'opacity-60')}>
          <Header d={d} />
          {d.notes.map((n) => (
            <Banner key={n} tone="info">
              {n}
            </Banner>
          ))}
          <SeriesChart d={d} />
          {d.comovement && <Comovement d={d} />}
          {d.quarters.length > 0 && <Quarters d={d} />}
        </div>
      )}
    </>
  )
}

/* ------------------------------------------------------------------------------------- header tiles */

function Header({ d }: { d: CreditData }) {
  const c = d.credit
  const o = d.options
  const flagCls = c ? { high: 'text-neg', elevated: 'text-warn', low: 'text-pos' }[c.flag] : 'text-faint'
  return (
    <Panel
      title={
        <span>
          {d.symbol}
          {d.name && <span className="font-normal text-muted"> · {d.name}</span>}
        </span>
      }
      sub={`${[d.industry, d.sector].filter(Boolean).join(' · ') || 'No sector on file'} · prices to ${d.as_of}${c ? ` · balance sheet ${c.period_end} (filed ${c.known})` : ''}`}
      right={
        c ? (
          <span className={cx('rounded-full border border-line px-2.5 py-1 text-xs font-semibold', flagCls)}>{FLAG_TEXT[c.flag]}</span>
        ) : undefined
      }
    >
      <div className="space-y-3 px-4 pb-4">
        {c && (
          <>
            <div className="text-xs text-muted">
              {c.hits.length ? (
                <>
                  Warning signs: <b className="text-fg">{c.hits.map((h) => HIT_TEXT[h]).join(' · ')}</b> ({c.hits.length} of 4; two or more = high).
                </>
              ) : (
                'None of the four warning signs (Merton PD > 2%, Z\'\' < 1.1, EBITDA < 2x interest, net debt > 5x EBITDA).'
              )}
            </div>
            <div className="text-[11px] font-medium tracking-wide text-faint uppercase">Balance sheet and default risk</div>
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-6">
              <MiniStat label="Merton PD (1 y)" value={pct(c.pd_iv, 1)} sub={`realized-vol PD ${pct(c.pd_rv, 1)}`} />
              <MiniStat label="Debt" value={bn(c.debt)} sub={`equity value ${bn(c.market_cap)}`} />
              <MiniStat label="Cash + ST inv." value={bn(c.cash)} sub={`due in 12 m ${bn(c.due_12m)}`} />
              <MiniStat label="Net debt / EBITDA" value={times(c.nd_ebitda)} sub={`EBITDA ${bn(c.ebitda)} / yr`} />
              <MiniStat label="EBITDA / interest" value={times(c.coverage)} sub={`interest ${bn(c.interest)} / yr`} />
              <MiniStat label="Altman Z''" value={num(c.z2, 2)} sub="< 1.1 distress, > 2.6 safe" />
              <MiniStat label="Market leverage" value={pct(c.leverage, 1)} sub="default point ÷ (it + equity)" />
              <MiniStat label="Due 12 m / cash" value={times(c.due_cash)} />
              <MiniStat label="Revenue growth" value={pct(c.rev_growth, 0)} sub="vs the same period a year ago" />
              <MiniStat label="Free cash flow" value={bn(c.fcf)} sub="per year (OCF − capex)" />
              <MiniStat label="Operating leases" value={bn(c.op_lease)} sub="not counted as debt" />
              <MiniStat label="New-debt 8-Ks (1 y)" value={String(c.n_203)} sub="item 2.03 filings" />
            </div>
          </>
        )}
        <div className="text-[11px] font-medium tracking-wide text-faint uppercase">What the options price {o.as_of && <span className="normal-case">({o.as_of})</span>}</div>
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-6">
          <MiniStat label="iv30" value={pct(o.iv30, 0)} sub={`realized 1 y ${pct(o.rv252, 0)}`} />
          <MiniStat label="IV rank (1 y)" value={pct(o.iv_rank, 0)} />
          <MiniStat label="Put skew (30 d)" value={o.skew30 === null ? '—' : `${num(o.skew30 * 100, 1)} pts`} sub="25Δ put IV − 50Δ put IV" />
          <MiniStat label="P(halve in 1 y)" value={pct(o.tail_haz, 0)} sub={o.tail_dte ? `from the ${Math.round(o.tail_dte)}-day put at ${num(o.tail_k, 2)}× spot` : 'no long-dated puts'} />
          <MiniStat label="Put/call (20 d)" value={num(o.pc20, 2)} sub={`1-y median ${num(o.pc_med, 2)}`} />
          <MiniStat label="Merton DD" value={c ? num(c.dd_iv, 2) : '—'} sub="std devs from default (iv30)" />
        </div>
      </div>
    </Panel>
  )
}

/* ------------------------------------------------------------------------------------- daily chart */

function SeriesChart({ d }: { d: CreditData }) {
  const p = usePalette()
  const phone = useIsPhone()
  const [range, setRange] = useRange('Max')
  const s = d.series
  const option = useMemo(() => {
    const start = rangeStart(d.as_of, range)
    const i0 = firstIndex(s.date, start)
    const ax = timeAxes(p, phone, (v) => `${Math.round(v * 100)}%`)
    const b = chartBase(p, phone, (v) => pct(v, 1))
    const pctAxis = (gi: number, name: string, extra: Record<string, unknown> = {}) => ({
      ...ax.yAxis, gridIndex: gi, name, nameTextStyle: { color: p.faint, align: 'left' },
      axisLabel: { color: p.faint, formatter: (v: number) => `${Math.round(v * 100)}%` }, ...extra,
    })
    const hasLev = s.leverage.some((x) => x !== null)
    // last-trade skews on thin early chains swing to -150 pts; scale the axis to the 2nd-98th percentile
    const sk = s.skew30.slice(i0).filter((x): x is number => x !== null).sort((a, b) => a - b)
    const q = (f: number) => (sk.length ? sk[Math.min(sk.length - 1, Math.max(0, Math.round(f * (sk.length - 1))))] : 0)
    const skLo = Math.min(0, q(0.02)), skHi = Math.max(0, q(0.98))
    const pad = Math.max(0.01, (skHi - skLo) * 0.1)
    return {
      ...b,
      tooltip: {
        ...b.tooltip,
        valueFormatter: undefined,
        formatter: tipFmt([(v) => pct(v, 1), (v) => pct(v, 1), (v) => pct(v, 0), (v) => `${num(v * 100, 1)} pts`]),
      },
      legend: { top: 0, textStyle: { color: p.muted, fontSize: 11 } },
      axisPointer: { link: [{ xAxisIndex: 'all' }] },
      grid: [
        { left: 8, right: phone ? 8 : 16, top: phone ? 78 : 36, height: phone ? '18%' : '24%', containLabel: true },
        { left: 8, right: phone ? 8 : 16, top: '45%', height: phone ? '20%' : '22%', containLabel: true },
        { left: 8, right: phone ? 8 : 16, top: '76%', bottom: 8, containLabel: true },
      ],
      xAxis: [
        { ...ax.xAxis, gridIndex: 0, axisLabel: { show: false } },
        { ...ax.xAxis, gridIndex: 1, axisLabel: { show: false } },
        { ...ax.xAxis, gridIndex: 2 },
      ],
      yAxis: [
        pctAxis(0, hasLev ? 'Market leverage' : 'Market leverage (no SEC debt data)', { min: 0 }),
        pctAxis(1, 'iv30'),
        { ...pctAxis(2, '30-day put skew, vol pts (axis cut at the 2nd-98th percentile)'), scale: false, min: skLo - pad, max: skHi + pad,
          axisLabel: { color: p.faint, formatter: (v: number) => `${num(v * 100, 0)}` } },
      ],
      series: [
        line('Market leverage', pairs(s.date, s.leverage, i0), p.neg, { areaStyle: { color: p.neg, opacity: 0.12 } }),
        line('Merton PD (iv30)', pairs(s.date, s.pd_iv, i0), p.faint, { lineStyle: { width: 1, color: p.faint, type: [3, 3] } }),
        line('iv30', pairs(s.date, s.iv30, i0), p.warn, { xAxisIndex: 1, yAxisIndex: 1 }),
        line('Put skew 25Δ−50Δ', pairs(s.date, s.skew30, i0), p.accent, {
          xAxisIndex: 2, yAxisIndex: 2, lineStyle: { width: 1.2, color: p.accent },
          markLine: { silent: true, symbol: 'none', data: [{ yAxis: 0 }], lineStyle: { color: p.faint, type: [4, 3] }, label: { show: false } },
        }),
      ],
    }
  }, [d, s, p, phone, range])
  return (
    <Panel
      title="Leverage, implied volatility and put skew, daily"
      sub="Market leverage = debt default point ÷ (default point + equity value), using only the debt filed by that day. It uses no option prices."
      right={<RangeSel value={range} onChange={setRange} />}
    >
      <div className="px-2 pb-3">
        <EChart option={option} height={phone ? 420 : 470} />
      </div>
    </Panel>
  )
}

/* ------------------------------------------------------------------------------------- correlation */

function Comovement({ d }: { d: CreditData }) {
  const p = usePalette()
  const phone = useIsPhone()
  const co = d.comovement!
  const option = useMemo(() => {
    const ax = timeAxes(p, phone, (v) => num(v, 1), { min: -1, max: 1, scale: false })
    const b = chartBase(p, phone, (v) => num(v, 2))
    return {
      ...b,
      ...ax,
      legend: { top: 0, textStyle: { color: p.muted, fontSize: 11 } },
      grid: { left: 8, right: phone ? 8 : 16, top: 32, bottom: 8, containLabel: true },
      series: [
        line('Δ leverage vs Δ iv30', pairs(d.series.date, co.rolling.iv30, 0), p.warn, {
          markLine: { silent: true, symbol: 'none', data: [{ yAxis: 0 }], lineStyle: { color: p.faint, type: 'solid' }, label: { show: false } },
        }),
        line('Δ leverage vs Δ put skew', pairs(d.series.date, co.rolling.skew30, 0), p.accent),
      ],
    }
  }, [d, co, p, phone])
  return (
    <div className="grid gap-4 lg:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
      <Panel title="Do the options move with leverage?" sub="Spearman rank correlation since 2024 (or since options started).">
        <div className="overflow-x-auto px-4 pb-3">
          <table className="w-full text-sm tabular-nums">
            <thead>
              <tr className="border-b border-line text-left text-[11px] tracking-wide text-faint uppercase">
                <th className="py-1.5 pr-3 font-medium">Leverage vs</th>
                <th className="py-1.5 pr-3 text-right font-medium">Levels</th>
                <th className="py-1.5 pr-3 text-right font-medium">Daily changes</th>
                <th className="py-1.5 text-right font-medium">Sessions</th>
              </tr>
            </thead>
            <tbody>
              {co.pairs.map((x) => (
                <tr key={x.key} className="border-b border-line/60">
                  <td className="py-1.5 pr-3 text-fg">{x.label}</td>
                  <td className="py-1.5 pr-3 text-right">{rho(x.level_rho)}</td>
                  <td className="py-1.5 pr-3 text-right font-semibold text-fg">{rho(x.change_rho)}</td>
                  <td className="py-1.5 text-right text-muted">{x.change_n}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <ul className="mt-2 space-y-1 text-xs text-muted">
            {co.pairs.map((x) => (
              <li key={x.key}>
                <b className="text-fg">{x.label}:</b> day to day, {strength(x.change_rho)} with leverage
                {x.change_rho !== null && Math.abs(x.change_rho) >= 0.1
                  ? x.change_rho > 0
                    ? ` (on days leverage rose, ${x.key === 'iv30' ? 'implied vol' : 'put skew'} tended to rise too).`
                    : ` (on days leverage rose, ${x.key === 'iv30' ? 'implied vol' : 'put skew'} tended to fall).`
                  : '.'}
              </li>
            ))}
            <li>Levels can line up just because both trend; the daily-change column is the better test.</li>
          </ul>
        </div>
      </Panel>
      <Panel title="Rolling 60-session correlation of daily changes" sub="Above 0: the options got more fearful on days leverage rose.">
        <div className="px-2 pb-3">
          <EChart option={option} height={phone ? 220 : 250} />
        </div>
      </Panel>
    </div>
  )
}

/* ------------------------------------------------------------------------------------- quarters + debt filings */

function Quarters({ d }: { d: CreditData }) {
  const rows = [...d.quarters].reverse()
  return (
    <div className="grid gap-4 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
      <Panel title="Quarter by quarter" sub="From each quarterly or annual filing; flows annualized.">
        <div className="overflow-x-auto px-4 pb-3">
          <table className="w-full text-sm whitespace-nowrap tabular-nums">
            <thead>
              <tr className="border-b border-line text-left text-[11px] tracking-wide text-faint uppercase">
                <th className="py-1.5 pr-3 font-medium">Quarter end</th>
                <th className="py-1.5 pr-3 font-medium">Filed</th>
                <th className="py-1.5 pr-3 text-right font-medium">Debt</th>
                <th className="py-1.5 pr-3 text-right font-medium">Cash</th>
                <th className="py-1.5 pr-3 text-right font-medium">ND/EBITDA</th>
                <th className="py-1.5 pr-3 text-right font-medium">Coverage</th>
                <th className="py-1.5 pr-3 text-right font-medium">Z''</th>
                <th className="py-1.5 text-right font-medium">Rev growth</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((q) => (
                <tr key={q.period_end} className="border-b border-line/60">
                  <td className="py-1.5 pr-3 text-fg">{q.period_end}</td>
                  <td className="py-1.5 pr-3 text-muted">{q.known}</td>
                  <td className="py-1.5 pr-3 text-right">{bn(q.debt)}</td>
                  <td className="py-1.5 pr-3 text-right">{bn(q.cash)}</td>
                  <td className="py-1.5 pr-3 text-right">{times(q.nd_ebitda)}</td>
                  <td className="py-1.5 pr-3 text-right">{times(q.coverage)}</td>
                  <td className="py-1.5 pr-3 text-right">{num(q.z2, 2)}</td>
                  <td className="py-1.5 text-right">{pct(q.rev_growth, 0)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Panel>
      <Panel title="New-debt filings" sub="8-K item 2.03: creation of a direct financial obligation.">
        <div className="px-4 pb-3 text-sm">
          {d.debt_events.length === 0 ? (
            <p className="text-xs text-faint">None since 2024.</p>
          ) : (
            <ul className="space-y-1">
              {d.debt_events.map((e) => (
                <li key={e.url} className="flex items-baseline justify-between gap-3">
                  <a href={e.url} target="_blank" rel="noreferrer" className="text-accent hover:underline">
                    {e.date}
                  </a>
                  <span className="truncate text-xs text-faint">items {e.items}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      </Panel>
    </div>
  )
}

/* ------------------------------------------------------------------------------------- about */

function About() {
  return (
    <>
      <p>
        <b>Debt</b> comes from the company's SEC XBRL filings (us-gaap, totals only). Companies tag debt differently, so each
        tagging style's total is computed and the largest within 200 days of the balance sheet is used; finance leases are
        added, operating leases are not. <b>Flows</b> (EBITDA, interest, cash flow) come from the latest year-to-date or
        annual filing, annualized.
      </p>
      <p>
        <b>Merton PD</b>: a one-year default probability from a simple structural model (Bharath-Shumway), with the
        default point = debt due in 12 months + half the rest, equity value = split-adjusted close × shares filed, and
        equity volatility = iv30 (or 1-year realized vol). <b>Flag</b>: high with two or more of the four warning signs,
        elevated with one.
      </p>
      <p>
        <b>Options</b>: iv30 and IV rank from lake.iv_daily; put skew from Black-Scholes IVs of the day's last trades
        (lake.option_greeks_daily); P(halve in 1 y) is the risk-neutral chance the stock ends below half of today's price,
        from the put struck nearest half of spot, annualized. Risk-neutral odds include a risk premium: they run above
        real-world odds.
      </p>
      <p>
        <b>Correlation</b>: market leverage uses no option price, so its link with iv30 and skew is not built in (the
        Merton PD uses iv30 and is left out). A snapshot and its history, not a forecast: the lake's option data starts in
        2024 and holds no defaults. Method and a 36-name study: research/ai_infra_credit in the repo.
      </p>
    </>
  )
}
