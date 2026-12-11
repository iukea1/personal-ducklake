import { ButtonLink, Card, ErrorBox, Hypo, Loading } from '../components/ui'
import { api, cached } from '../lib/api'
import { int, longDate, money, monthYear, spct } from '../lib/format'
import { Link } from '../lib/router'
import { useAsync } from '../lib/useAsync'
import type { Landing as LandingT } from '../lib/types'

export function Landing() {
  const d = useAsync<LandingT>('landing', () => cached('landing', api.landing))
  const s = d.data?.showcase
  const ideas = d.data?.ideas
  const scale = d.data?.scale
  return (
    <div className="grid gap-14 sm:gap-20">
      {/* hero */}
      <section className="grid items-center gap-8 lg:grid-cols-[1.1fr_1fr]">
        <div>
          <p className="text-sm font-semibold uppercase tracking-wider text-accent-ink">The honest options backtester</p>
          <h1 className="mt-2 text-4xl font-bold leading-[1.05] tracking-tight text-ink sm:text-6xl">Know before you trade.</h1>
          <p className="mt-4 max-w-xl text-lg text-muted">
            Test an options idea on recorded option prices, see what it would have done next to simply holding SPY, and open every
            trade behind the number, down to the cent.
          </p>
          <div className="mt-6 flex flex-wrap gap-3">
            <ButtonLink to="/demo">Take the 2-minute tour</ButtonLink>
            <ButtonLink to="/app/build" variant="secondary">
              Build a plan
            </ButtonLink>
          </div>
        </div>
        <Card className="shadow-sm">
          {d.loading && <Loading what="Loading a real result" />}
          {d.error && <ErrorBox error={d.error} />}
          {s && (
            <div>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="text-sm font-semibold text-ink">Own SPY + sell one monthly put</p>
                <Hypo />
              </div>
              <p className="mt-3 text-sm text-muted">
                {money(s.capital)} from {longDate(s.start)} to {longDate(s.end)} became
              </p>
              <p className="num text-4xl font-bold tracking-tight">{money(s.final_equity)}</p>
              <p className="num mt-1 text-[15px]">
                SPY alone: <b>{money(s.bench_final)}</b>{' '}
                <span className={(s.vs_bench ?? 0) >= 0 ? 'font-semibold text-gain' : 'font-semibold text-loss'}>
                  ({(s.vs_bench ?? 0) >= 0 ? '+' : ''}
                  {money(s.vs_bench)} vs SPY)
                </span>
              </p>
              <dl className="num mt-4 grid grid-cols-2 gap-3 border-t border-rule pt-4 text-sm">
                <div>
                  <dt className="text-muted">Worst stretch</dt>
                  <dd className="text-lg font-semibold text-loss">{money(s.worst_stretch?.dollars)}</dd>
                  <dd className="text-xs text-muted">
                    {monthYear(s.worst_stretch?.peak_date)} to {monthYear(s.worst_stretch?.trough_date)}
                  </dd>
                </div>
                <div>
                  <dt className="text-muted">Worst single trade</dt>
                  <dd className="text-lg font-semibold text-loss">{money(s.worst_trade?.pnl, 2)}</dd>
                  <dd className="text-xs text-muted">{s.journal_ok ? 'reconciled in the audit journal' : ''}</dd>
                </div>
              </dl>
              <Link to={`/app/run/${s.id}?lens=answer`} className="mt-4 inline-flex min-h-11 items-center font-semibold text-accent-ink underline underline-offset-2">
                Open this run
              </Link>
            </div>
          )}
        </Card>
      </section>

      {/* honesty */}
      {ideas && ideas.tested > 0 && (
        <section aria-labelledby="honest-h" className="rounded-2xl border border-rule bg-soft p-5 sm:p-8">
          <div className="grid gap-6 lg:grid-cols-[1fr_1.3fr]">
            <div>
              <h2 id="honest-h" className="text-3xl font-bold tracking-tight sm:text-4xl">
                {ideas.trailed} of {ideas.tested} popular ideas trailed SPY.
              </h2>
              <p className="mt-3 text-[15px] text-muted">
                We ran the ideas people ask about most and kept the results, good or bad. Most option income plans earned less than
                just holding the index over the same months. Optlab shows you that before you trade, not after.
              </p>
              <div className="mt-3">
                <Hypo />
              </div>
            </div>
            <ul className="grid gap-2">
              {ideas.rows.map((r) => (
                <li key={r.goal}>
                  <Link
                    to={`/app/run/${r.run_id}?lens=answer`}
                    className="flex min-h-11 items-center justify-between gap-3 rounded-lg border border-rule bg-white px-3 py-2.5 text-ink no-underline hover:border-accent"
                  >
                    <span className="text-[15px] font-semibold">{r.title}</span>
                    <span className="num shrink-0 text-right text-sm">
                      <span className="font-semibold text-ink">{spct(r.total_return, 1)}</span>
                      <span className="text-muted">
                        {' '}
                        vs {r.bench_symbol} {spct(r.bench_total_return, 1)}
                      </span>
                      <span className={`ml-2 rounded px-1.5 py-0.5 text-xs font-semibold ${r.beat_bench ? 'bg-gain-soft text-gain' : 'bg-loss-soft text-loss'}`}>
                        {r.beat_bench ? 'beat' : 'trailed'}
                      </span>
                    </span>
                  </Link>
                </li>
              ))}
            </ul>
          </div>
        </section>
      )}

      {/* scale */}
      {scale && (
        <section aria-labelledby="scale-h">
          <h2 id="scale-h" className="text-2xl font-bold tracking-tight">Real data, all of it kept</h2>
          <dl className="num mt-4 grid grid-cols-2 gap-3 lg:grid-cols-4">
            <ScaleStat label="Backtests saved" value={int(scale.saved_runs)} sub="every one reopenable" />
            <ScaleStat label="Option trades simulated" value={int(scale.simulated_trades)} sub="across saved runs" />
            <ScaleStat label="Market sessions of regime data" value={int(scale.regime_sessions ?? null)} sub={scale.regime_start ? `VIX and S&P 500 since ${monthYear(scale.regime_start)}` : ''} />
            <ScaleStat label="Option prices from" value={monthYear(scale.options_start ?? null)} sub={scale.regime_end ? `through ${longDate(scale.regime_end)}` : ''} />
          </dl>
        </section>
      )}

      {/* how it works */}
      <section aria-labelledby="how-h">
        <h2 id="how-h" className="text-2xl font-bold tracking-tight">How it works</h2>
        <ol className="mt-4 grid gap-3 md:grid-cols-3">
          {[
            ['Pick a goal', 'Start from what you want: income from shares you own, getting paid to wait, beating the index.'],
            ['Answer three questions', 'What you start with, what the options should do, how careful to be. See today’s trade and what could go wrong before you run it.'],
            ['Read the answer, then the proof', 'One number against SPY first. Then the breakdown, the variants, and every journal row behind each trade.'],
          ].map(([t, x], i) => (
            <li key={t} className="rounded-xl border border-rule bg-white p-5">
              <span className="num inline-flex h-8 w-8 items-center justify-center rounded-full bg-ink text-sm font-bold text-white">{i + 1}</span>
              <h3 className="mt-3 text-lg font-semibold">{t}</h3>
              <p className="mt-1 text-[15px] text-muted">{x}</p>
            </li>
          ))}
        </ol>
      </section>

      {/* lenses */}
      <section aria-labelledby="lens-h">
        <h2 id="lens-h" className="text-2xl font-bold tracking-tight">One result, three lenses</h2>
        <p className="mt-1 text-[15px] text-muted">Read as far as you need. Every lens shows the same run.</p>
        <div className="mt-4 grid gap-3 md:grid-cols-3">
          {[
            ['Answer', 'What your money would have become next to SPY, the worst stretch in dollars and dates, where the difference came from, and which markets it was tested through.'],
            ['Breakdown', 'Stats side by side with SPY, drawdowns, exit reasons, the spread of trade results, how it did in calm and fearful markets, and every month.'],
            ['Audit', 'Risk figures, buying power, capacity, the assumptions the engine used, and the journal of any trade with rows that sum to the cent.'],
          ].map(([t, x]) => (
            <div key={t} className="rounded-xl border border-rule bg-white p-5">
              <h3 className="text-lg font-semibold text-accent-ink">{t}</h3>
              <p className="mt-1 text-[15px] text-muted">{x}</p>
            </div>
          ))}
        </div>
      </section>

      {/* plans */}
      <section aria-labelledby="plans-h">
        <h2 id="plans-h" className="text-2xl font-bold tracking-tight">Plans</h2>
        <div className="mt-4 grid gap-3 md:grid-cols-3">
          {[
            ['Starter', '[YOUR PRICE]', ['Goal gallery and guided builder', 'Answer lens on every run', 'SPY and large ETFs']],
            ['Pro', '[YOUR PRICE]', ['Everything in Starter', 'Breakdown, Audit and Compare lenses', 'Any optionable US ticker', 'Full trade journals and CSV export']],
            ['Team', '[YOUR PRICE]', ['Everything in Pro', 'Shared runs and comments', 'Capacity studies for larger accounts']],
          ].map(([name, price, feats]) => (
            <div key={name as string} className={`rounded-xl border bg-white p-5 ${name === 'Pro' ? 'border-accent' : 'border-rule'}`}>
              <h3 className="text-lg font-semibold">{name}</h3>
              <p className="num mt-1 text-2xl font-bold">
                {price} <span className="text-sm font-normal text-muted">/ month</span>
              </p>
              <ul className="mt-3 grid gap-1.5 text-[15px] text-ink">
                {(feats as string[]).map((f) => (
                  <li key={f} className="flex gap-2">
                    <span aria-hidden className="text-accent">✓</span>
                    {f}
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </div>
      </section>

      <section className="rounded-2xl bg-ink p-6 text-white sm:p-10">
        <h2 className="text-3xl font-bold tracking-tight">See it on a real run.</h2>
        <p className="mt-2 max-w-xl text-white/85">The tour walks through one plan from goal to the journal of its worst trade. Nothing in it is made up.</p>
        <div className="mt-5 flex flex-wrap gap-3">
          <ButtonLink to="/demo" variant="secondary">
            Start the tour
          </ButtonLink>
          <ButtonLink to="/app" className="!border-white/40 !bg-transparent hover:!bg-white/10">
            Open the app
          </ButtonLink>
        </div>
      </section>
    </div>
  )
}

function ScaleStat({ label, value, sub }: { label: string; value: string; sub: string }) {
  return (
    <div className="rounded-xl border border-rule bg-white p-4">
      <dt className="text-sm text-muted">{label}</dt>
      <dd className="mt-1 text-2xl font-bold">{value}</dd>
      {sub && <dd className="text-xs text-muted">{sub}</dd>}
    </div>
  )
}
