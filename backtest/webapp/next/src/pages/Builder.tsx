import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { Button, Card, ErrorBox, H2, Hypo, Loading, Note } from '../components/ui'
import { api, cached, dropCache, type PlanRequest } from '../lib/api'
import { longDate, money, monthYear, num, pct, spct } from '../lib/format'
import { RISKS, STRATEGIES, WINDOWS, buildRequest, planLabel, premortemChecks, strategy, windowRange, type WindowKey } from '../lib/plan'
import { Link, navigate } from '../lib/router'
import { useAsync } from '../lib/useAsync'
import type { Answers, Goal, OptPreview, PfPreview, Premortem, TickerInfo } from '../lib/types'

const TICKERS = ['SPY', 'QQQ', 'IWM', 'AAPL', 'MSFT', 'KO']

/** /app/build: the goal (if any) seeds the answers. */
export function BuilderPage({ goalId }: { goalId: string | null }) {
  const g = useAsync<Goal[]>(goalId ? 'goals' : null, () => cached('goals', api.goals))
  if (goalId && g.loading) return <Loading what="Loading the goal" />
  const goal = g.data?.find((x) => x.id === goalId) ?? null
  return (
    <div>
      <h1 className="text-3xl font-bold tracking-tight sm:text-4xl">Build a plan</h1>
      <p className="mt-2 max-w-2xl text-[15px] text-muted">
        {goal ? `Starting from “${goal.title}”. ` : ''}Three questions. The right side shows the trade you would place today and how it
        could go wrong, from live data, before anything runs.
      </p>
      <p className="mt-1 text-[15px]">
        <Link to="/app/advanced" className="inline-flex min-h-11 items-center font-semibold text-accent-ink underline underline-offset-2">
          Need more control? Advanced builder
        </Link>
      </p>
      <div className="mt-6">
        <Builder key={goalId ?? 'blank'} initial={goal?.answers ?? null} />
      </div>
    </div>
  )
}

export function Builder({
  initial,
  initialWindow = 'all',
  demo,
}: {
  initial: Answers | null
  initialWindow?: WindowKey
  /** the demo: no run, a button that continues the tour instead */
  demo?: { label: string; onContinue: () => void }
}) {
  const [a, setA] = useState<Answers>(() => ({
    start: 'shares', ticker: 'SPY', strategy: 'put_overlay', risk: 'balanced', capital: 100000, ...(initial ?? {}),
  }))
  const [tickerText, setTickerText] = useState(a.ticker)
  const [win, setWin] = useState<WindowKey>(initialWindow)
  const [running, setRunning] = useState(false)
  const [runError, setRunError] = useState<string | null>(null)
  const set = (p: Partial<Answers>) => setA((o) => ({ ...o, ...p }))

  // ticker: validated against the lake (first load of a new ticker can take ~15 s)
  useEffect(() => {
    const t = tickerText.trim().toUpperCase()
    if (!t || t === a.ticker) return
    const h = setTimeout(() => set({ ticker: t }), 500)
    return () => clearTimeout(h)
  }, [tickerText, a.ticker])
  const tk = useAsync<TickerInfo>(a.ticker, () => cached(`ticker:${a.ticker}`, () => api.ticker(a.ticker)))
  const range = tk.data ? windowRange(win, tk.data.options_start, tk.data.last_date) : null
  const req: PlanRequest | null = useMemo(() => (range ? buildRequest(a, range.start, range.end) : null), [a, range?.start, range?.end])
  const reqKey = req ? JSON.stringify(req) : null

  // preview (debounced, the newest request wins)
  const [pv, setPv] = useState<{ key: string; opt: OptPreview | null; pf: PfPreview | null; error: string | null } | null>(null)
  const ctl = useRef<AbortController | null>(null)
  useEffect(() => {
    if (!req || !reqKey) return
    const h = setTimeout(() => {
      ctl.current?.abort()
      const c = new AbortController()
      ctl.current = c
      api.preview(req, c.signal).then(
        (r) =>
          setPv(r.kind === 'options' ? { key: reqKey, opt: r.p, pf: null, error: null } : { key: reqKey, opt: r.p.overlay, pf: r.p, error: null }),
        (e: Error) => e.name !== 'AbortError' && setPv({ key: reqKey, opt: null, pf: null, error: e.message }),
      )
    }, 350)
    return () => clearTimeout(h)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reqKey])

  const stale = !!pv && pv.key !== reqKey
  const opt = stale ? null : (pv?.opt ?? null)
  const checks = useMemo(() => (opt ? premortemChecks(a.strategy, opt, a.ticker) : []), [opt, a.strategy, a.ticker])
  const pmKey = opt?.ok && range && checks.length ? JSON.stringify([a.ticker, range.start, range.end, opt.dte, checks.map((c) => [c.id, c.side, c.move.toFixed(4)])]) : null
  const pm = useAsync<Premortem>(pmKey, () =>
    api.premortem({ ticker: a.ticker, start: range!.start, end: range!.end, horizon_days: opt!.dte ?? 30, checks: checks.map(({ id, side, move }) => ({ id, side, move })) }))

  const run = async () => {
    if (!req) return
    setRunning(true)
    setRunError(null)
    try {
      const r = await api.backtest(req, planLabel(a))
      dropCache('goals')
      dropCache('landing')
      navigate(`/app/run/${r.id}?lens=answer`)
    } catch (e) {
      setRunError((e as Error).message)
      setRunning(false)
    }
  }

  const strategies = STRATEGIES.filter((s) => s.start === a.start)
  return (
    <div className="grid items-start gap-5 lg:grid-cols-[1fr_minmax(0,26rem)]">
      <div className="grid gap-4">
        <Question n={1} title="What are you starting with?" tour="q1">
          <Choices
            name="start"
            value={a.start}
            onChange={(v) => {
              const s = STRATEGIES.find((x) => x.start === v)!
              set({ start: v as Answers['start'], strategy: s.key })
            }}
            options={[
              { value: 'shares', label: 'Shares I own', text: 'Hold the stock or fund and add options to it.' },
              { value: 'cash', label: 'Cash', text: 'No shares; the options are the whole plan.' },
            ]}
          />
          <div className="mt-4 grid gap-4 sm:grid-cols-2">
            <div>
              <label htmlFor="ticker" className="text-sm font-semibold">
                {a.start === 'shares' ? 'Which stock or fund?' : 'Options on which stock or fund?'}
              </label>
              <input
                id="ticker"
                value={tickerText}
                onChange={(e) => setTickerText(e.target.value.toUpperCase())}
                autoComplete="off"
                spellCheck={false}
                className="mt-1 block min-h-11 w-full rounded-lg border border-rule px-3 text-[15px] uppercase"
                aria-describedby="ticker-help"
              />
              <div className="mt-2 flex flex-wrap gap-1.5" aria-label="Quick picks">
                {TICKERS.map((t) => (
                  <button
                    key={t}
                    type="button"
                    onClick={() => {
                      setTickerText(t)
                      set({ ticker: t })
                    }}
                    aria-pressed={a.ticker === t}
                    className={`min-h-11 min-w-11 rounded-lg border px-2.5 text-sm font-semibold ${a.ticker === t ? 'border-accent bg-accent-soft text-accent-ink' : 'border-rule text-ink hover:border-accent'}`}
                  >
                    {t}
                  </button>
                ))}
              </div>
              <p id="ticker-help" className="mt-1 text-xs text-muted" aria-live="polite">
                {tk.loading ? `Loading ${a.ticker} from the lake…` : tk.error ? tk.error : tk.data ? `${tk.data.ticker} last close ${money(tk.data.spot, 2)} on ${longDate(tk.data.last_date)}` : ''}
              </p>
            </div>
            <div>
              <label htmlFor="capital" className="text-sm font-semibold">
                How much money?
              </label>
              <div className="relative mt-1">
                <span className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-muted" aria-hidden>
                  $
                </span>
                <input
                  id="capital"
                  type="number"
                  inputMode="numeric"
                  min={1000}
                  step={1000}
                  value={a.capital ?? 100000}
                  onChange={(e) => set({ capital: Math.max(1000, Number(e.target.value) || 0) })}
                  className="num block min-h-11 w-full rounded-lg border border-rule pl-7 pr-3 text-[15px]"
                />
              </div>
              <p className="mt-1 text-xs text-muted">{a.start === 'shares' ? 'All of it buys shares; options use the spare buying power.' : 'Held as cash; options are sized on it.'}</p>
            </div>
          </div>
        </Question>

        <Question n={2} title="What should the options do?" tour="q2">
          <Choices
            name="strategy"
            value={a.strategy}
            onChange={(v) => set({ strategy: v as Answers['strategy'] })}
            options={strategies.map((s) => ({ value: s.key, label: s.label, text: s.what }))}
          />
        </Question>

        <Question n={3} title="How careful should it be?" tour="q3">
          <Choices
            name="risk"
            value={a.risk}
            onChange={(v) => set({ risk: v as Answers['risk'] })}
            options={RISKS.map((r) => ({ value: r.key, label: r.label, text: r.text }))}
            cols={3}
          />
          <div className="mt-4">
            <label htmlFor="window" className="text-sm font-semibold">
              Test window
            </label>
            <select
              id="window"
              value={win}
              onChange={(e) => setWin(e.target.value as WindowKey)}
              className="mt-1 block min-h-11 w-full rounded-lg border border-rule bg-white px-3 text-[15px] sm:w-auto"
            >
              {WINDOWS.map((w) => (
                <option key={w.key} value={w.key}>
                  {w.label}
                </option>
              ))}
            </select>
            {range && (
              <p className="mt-1 text-xs text-muted">
                {longDate(range.start)} to {longDate(range.end)}. Monthly entries, 45 days to expiry, take profit at 50%.
              </p>
            )}
          </div>
        </Question>
      </div>

      <div className="grid gap-4 self-start lg:sticky lg:top-4">
        <Card tour="preview">
          <H2 sub={opt?.date ? `From the close of ${longDate(opt.date)}.` : 'Live from the latest close.'}>If you started today</H2>
          {(!pv || stale) && !pv?.error && <Loading what="Pricing today’s trade" />}
          {pv?.error && !stale && <ErrorBox error={pv.error} />}
          {pv && !stale && !pv.error && <TodayTrade a={a} opt={opt} pf={pv.pf} />}
        </Card>
        <Card tour="premortem">
          <H2 sub={`${strategy(a.strategy).risk}`}>What could go wrong</H2>
          {opt?.ok && checks.length > 0 ? (
            <PremortemView checks={checks} pm={pm.data} loading={pm.loading} error={pm.error} opt={opt} ticker={a.ticker} />
          ) : (
            <p className="text-sm text-muted">{opt && !opt.ok ? 'No trade qualifies today, so there is nothing to stress yet.' : 'Waiting for today’s trade…'}</p>
          )}
        </Card>
        <div className="grid gap-2">
          {demo ? (
            <Button onClick={demo.onContinue}>{demo.label}</Button>
          ) : (
            <Button onClick={run} disabled={!req || running} aria-busy={running}>
              {running ? 'Running the backtest…' : 'Run the backtest'}
            </Button>
          )}
          {running && <p className="text-xs text-muted" role="status">Simulating every session in the window on recorded prices; usually a few seconds.</p>}
          {runError && <ErrorBox error={runError} />}
          <p className="text-xs text-muted">Saved as “{planLabel(a)}”. Results are hypothetical.</p>
        </div>
      </div>
    </div>
  )
}

function Question({ n, title, children, tour }: { n: number; title: string; children: ReactNode; tour: string }) {
  return (
    <section data-tour={tour} className="rounded-xl border border-rule bg-white p-4 sm:p-5" aria-labelledby={`q${n}-h`}>
      <h2 id={`q${n}-h`} className="flex items-center gap-3 text-lg font-semibold">
        <span className="num inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-ink text-sm font-bold text-white">{n}</span>
        {title}
      </h2>
      <div className="mt-3">{children}</div>
    </section>
  )
}

function Choices({
  name,
  value,
  onChange,
  options,
  cols = 2,
}: {
  name: string
  value: string
  onChange: (v: string) => void
  options: { value: string; label: string; text: string }[]
  cols?: 2 | 3
}) {
  return (
    <fieldset>
      <legend className="sr-only">{name}</legend>
      <div className={`grid gap-2 ${cols === 3 ? 'sm:grid-cols-3' : 'sm:grid-cols-2'}`}>
        {options.map((o) => (
          <label
            key={o.value}
            className={`flex min-h-11 cursor-pointer gap-3 rounded-lg border p-3 ${value === o.value ? 'border-accent bg-accent-soft' : 'border-rule hover:border-accent'}`}
          >
            <input type="radio" name={name} value={o.value} checked={value === o.value} onChange={() => onChange(o.value)} className="mt-0.5 h-5 w-5 shrink-0 accent-accent" />
            <span>
              <span className="block text-[15px] font-semibold text-ink">{o.label}</span>
              <span className="block text-sm text-muted">{o.text}</span>
            </span>
          </label>
        ))}
      </div>
    </fieldset>
  )
}

function TodayTrade({ a, opt, pf }: { a: Answers; opt: OptPreview | null; pf: PfPreview | null }) {
  if (!opt) return <p className="text-sm text-muted">No options in this plan.</p>
  if (!opt.ok) return <Note tone="warn">No trade qualifies today: {opt.reason}</Note>
  const contracts = a.strategy === 'covered_call' || a.strategy === 'collar'
    ? (pf?.overlay_by_holding?.[0]?.contracts ?? opt.contracts_at_start ?? 0)
    : (opt.contracts_at_start ?? 0)
  const credit = opt.credit ?? 0
  const legs = opt.legs ?? []
  return (
    <div className="num text-[15px]">
      {pf && (
        <p className="text-sm text-muted">
          {money(pf.stock_value)} buys {num(pf.holdings[0]?.shares ?? 0, 1)} {a.ticker} shares at {money(pf.holdings[0]?.price, 2)}.
        </p>
      )}
      <ul className="mt-2 grid gap-1">
        {legs.map((l) => (
          <li key={l.contract} className="flex justify-between gap-2">
            <span>
              {l.side < 0 ? 'Sell' : 'Buy'} {Math.abs(l.side) > 1 ? `${Math.abs(l.side)}× ` : ''}
              {a.ticker} ${l.strike} {l.kind === 'P' ? 'put' : 'call'}
            </span>
            <span className="text-muted">
              {money(l.price, 2)} · Δ {num(Math.abs(l.delta ?? 0), 2)}
            </span>
          </li>
        ))}
      </ul>
      <p className="mt-1 text-sm text-muted">
        Expires {longDate(opt.expiration)} ({opt.dte} days). {a.ticker} at {money(opt.spot, 2)}.
      </p>
      <dl className="mt-3 grid grid-cols-2 gap-2">
        <div className="rounded-lg bg-soft p-2.5">
          <dt className="text-xs text-muted">{credit >= 0 ? 'Premium collected' : 'Cost'}</dt>
          <dd className="font-semibold">
            {money(Math.abs(credit) * 100 * Math.max(contracts, 1), 0)}
            <span className="text-xs font-normal text-muted"> for {Math.max(contracts, 1)} contract{contracts === 1 ? '' : 's'}</span>
          </dd>
        </div>
        <div className="rounded-lg bg-soft p-2.5">
          <dt className="text-xs text-muted">Chance it expires profitable</dt>
          <dd className="font-semibold">{pct(opt.pop ?? null, 0)}</dd>
        </div>
        <div className="rounded-lg bg-soft p-2.5">
          <dt className="text-xs text-muted">Max gain per contract</dt>
          <dd className="font-semibold text-gain">{opt.max_profit === null ? 'unlimited' : money(opt.max_profit)}</dd>
        </div>
        <div className="rounded-lg bg-soft p-2.5">
          <dt className="text-xs text-muted">Max loss per contract</dt>
          <dd className="font-semibold text-loss">{opt.max_loss === null ? 'unlimited' : money(opt.max_loss)}</dd>
        </div>
      </dl>
      {contracts === 0 && <p className="mt-2 text-sm text-warn">At this amount the plan sizes to 0 contracts today; add money or pick a cheaper ticker.</p>}
      {!!pf?.warnings?.length && <p className="mt-2 text-xs text-warn">{pf.warnings.join(' ')}</p>}
    </div>
  )
}

function PremortemView({
  checks,
  pm,
  loading,
  error,
  opt,
  ticker,
}: {
  checks: ReturnType<typeof premortemChecks>
  pm: Premortem | null
  loading: boolean
  error: string | null
  opt: OptPreview
  ticker: string
}) {
  const byId = new Map(pm?.checks.map((c) => [c.id, c]) ?? [])
  return (
    <div className="text-[15px]">
      <p className="font-semibold text-ink">This plan loses money if…</p>
      <ul className="mt-2 grid gap-3">
        {checks.map((c) => {
          const r = byId.get(c.id)
          return (
            <li key={c.id} className="rounded-lg border border-rule p-3">
              <p className="text-ink">
                {c.text} <span className="num font-semibold">({spct(c.move, 1)})</span>
              </p>
              {r && (
                <p className="num mt-1 text-sm text-muted">
                  A {c.side === 'down' ? 'fall' : 'rise'} that big within {opt.dte} days happened in{' '}
                  <b className="text-ink">{pct(r.all.share, 1)}</b> of windows since {monthYear(pm!.history_start)} and{' '}
                  <b className="text-ink">{pct(r.window.share, 1)}</b> in your test window.
                  {c.id === 'strike' || c.id === 'cap'
                    ? ` Monthly entries that finished past it: ${r.monthly.hits} of ${r.monthly.n}.`
                    : ''}
                </p>
              )}
            </li>
          )
        })}
      </ul>
      {loading && <Loading what={`Checking ${ticker}'s history`} />}
      {error && <ErrorBox error={error} />}
      {pm?.worst_month && (
        <p className="num mt-3 text-sm text-muted">
          Worst calendar month for {ticker} in your window: <b className="text-loss">{spct(pm.worst_month.ret, 1)}</b> ({monthYear(pm.worst_month.month + '-01')}).
          {pm.worst_move && (
            <>
              {' '}
              Worst {opt.dte}-day move: <b className="text-loss">{spct(pm.worst_move.ret, 1)}</b> from {longDate(pm.worst_move.start)}.
            </>
          )}
        </p>
      )}
      <div className="mt-3">
        <Hypo />
      </div>
    </div>
  )
}
