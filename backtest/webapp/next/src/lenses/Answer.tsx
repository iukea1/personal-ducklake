import { useMemo } from 'react'
import { Card, H2, Hypo, Note } from '../components/ui'
import { EChart, useIsPhone } from '../components/EChart'
import { equityOption, yearlyOption } from '../lib/charts'
import { longDate, money, monthYear, num, pct, smoney, spct } from '../lib/format'
import type { Context, Regime, Run } from '../lib/types'

export function Answer({ run, ctx }: { run: Run; ctx: Context }) {
  const phone = useIsPhone()
  const b = ctx.brief
  const bench = b.bench_symbol
  const ws = ctx.worst_stretch
  const eq = useMemo(() => equityOption(run, ws, bench, phone), [run, ws, bench, phone])
  const yr = useMemo(() => yearlyOption(run, bench, phone), [run, bench, phone])
  const ahead = (b.vs_bench ?? 0) >= 0
  return (
    <div className="grid gap-4">
      <Card tour="hero">
        <div className="flex flex-wrap items-center gap-2">
          <Hypo />
          <span className="text-sm text-muted">
            {longDate(b.start)} to {longDate(b.end)}
          </span>
        </div>
        <p className="mt-3 text-[15px] text-muted">
          {money(b.capital)} put into this plan would have become
        </p>
        <p className="num text-4xl font-bold tracking-tight text-ink sm:text-5xl">{money(b.final_equity)}</p>
        <p className="mt-2 text-[15px] text-ink">
          Holding {bench} instead: <span className="num font-semibold">{money(b.bench_final)}</span>
        </p>
        <p className={`num mt-1 text-lg font-semibold ${ahead ? 'text-gain' : 'text-loss'}`}>
          {ahead ? `${money(b.vs_bench)} more than ${bench}` : `${money(Math.abs(b.vs_bench ?? 0))} less than ${bench}`}
          <span className="ml-2 text-sm font-medium text-muted">
            ({spct(b.total_return, 1)} vs {spct(b.bench_total_return, 1)})
          </span>
        </p>
        <div className="mt-4">
          <EChart option={eq} height={phone ? 240 : 320} label={`Equity of this plan vs ${bench} buy-and-hold, with the worst stretch shaded`} />
        </div>
      </Card>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card tour="worst-stretch">
          <H2 sub="The largest drop in dollars from a previous high.">Worst stretch</H2>
          {ws && ws.peak_date ? (
            <>
              <p className="num text-3xl font-bold text-loss">{money(ws.dollars)}</p>
              <p className="num mt-1 text-[15px] text-ink">
                {pct(ws.pct, 1)} from {money(ws.peak)} on {longDate(ws.peak_date)} down to {money(ws.trough)} on{' '}
                {longDate(ws.trough_date)}.
              </p>
              <p className="mt-1 text-sm text-muted">
                {ws.recovered_date
                  ? `Back at the old high on ${longDate(ws.recovered_date)}, ${ws.days} days after the peak.`
                  : `Still below the old high at the end of the test (${ws.days} days).`}
              </p>
              {ctx.bench_worst_stretch && ctx.bench_worst_stretch.peak_date && (
                <p className="num mt-3 text-sm text-muted">
                  {bench} on its own: {money(ctx.bench_worst_stretch.dollars)} ({pct(ctx.bench_worst_stretch.pct, 1)}),{' '}
                  {longDate(ctx.bench_worst_stretch.peak_date)} to {longDate(ctx.bench_worst_stretch.trough_date)}.
                </p>
              )}
            </>
          ) : (
            <p className="text-sm text-muted">The plan never fell below a previous high.</p>
          )}
        </Card>

        <Card tour="where-from">
          <H2 sub={`How the ${money(ctx.attribution.total)} difference vs ${bench} adds up.`}>Where the extra came from</H2>
          <WhereFrom ctx={ctx} />
        </Card>
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <H2 sub="Calendar-year returns; the first and last years are partial.">Year by year</H2>
          <EChart option={yr} height={240} label={`Yearly returns of this plan vs ${bench}`} />
        </Card>
        <RegimeBadge r={ctx.regime} />
      </div>
    </div>
  )
}

function WhereFrom({ ctx }: { ctx: Context }) {
  const rows = ctx.attribution.rows
  if (!rows.length) return <p className="text-sm text-muted">No benchmark to compare with.</p>
  const max = Math.max(...rows.map((r) => Math.abs(r.value)), 1)
  return (
    <div>
      <ul className="grid gap-2">
        {rows.map((r) => (
          <li key={r.key} className="grid grid-cols-[1fr_auto] items-center gap-x-3 gap-y-1">
            <span className="text-sm text-ink">{r.label}</span>
            <span className={`num text-sm font-semibold ${r.value >= 0 ? 'text-gain' : 'text-loss'}`}>{smoney(r.value)}</span>
            <span className="col-span-2 h-1.5 rounded-full bg-soft" aria-hidden>
              <span
                className={`block h-1.5 rounded-full ${r.value >= 0 ? 'bg-gain' : 'bg-loss'}`}
                style={{ width: `${Math.max(2, (Math.abs(r.value) / max) * 100)}%` }}
              />
            </span>
          </li>
        ))}
      </ul>
      <div className="num mt-3 flex justify-between border-t border-rule pt-2 text-sm font-semibold">
        <span>Total vs {ctx.attribution.bench_symbol}</span>
        <span className={(ctx.attribution.total ?? 0) >= 0 ? 'text-gain' : 'text-loss'}>{smoney(ctx.attribution.total)}</span>
      </div>
    </div>
  )
}

export function RegimeBadge({ r }: { r: Regime }) {
  const bear = r.bear_market
  return (
    <Card tour="regime">
      <div className="flex flex-wrap items-center gap-2">
        <span
          className={`inline-flex items-center rounded-md border px-2.5 py-1 text-sm font-semibold ${
            bear ? 'border-gain/30 bg-gain-soft text-gain' : 'border-warn/30 bg-warn-soft text-warn'
          }`}
        >
          {r.label}
        </span>
      </div>
      <p className="mt-2 text-sm text-muted">
        Window {longDate(r.start)} to {longDate(r.end)}
        {r.sessions ? ` (${r.sessions} sessions)` : ''}.
      </p>
      <dl className="num mt-3 grid grid-cols-2 gap-3 text-sm sm:grid-cols-3">
        <div>
          <dt className="text-muted">SPY return</dt>
          <dd className="text-base font-semibold">{spct(r.spy_return, 1)}</dd>
        </div>
        <div>
          <dt className="text-muted">SPY max drawdown</dt>
          <dd className="text-base font-semibold text-loss">{pct(r.spy_max_drawdown, 1)}</dd>
        </div>
        <div>
          <dt className="text-muted">Highest VIX close</dt>
          <dd className="text-base font-semibold">
            {num(r.vix_max, 1)} <span className="text-xs font-normal text-muted">{r.vix_max_date ? monthYear(r.vix_max_date) : ''}</span>
          </dd>
        </div>
      </dl>
      {!bear && (
        <div className="mt-3">
        <Note tone="warn">
          <span className="text-warn">
            The S&amp;P 500 never fell 20% from its high in this window (deepest {pct(r.spx_worst_drawdown, 1)}).
            {r.last_bear_before ? ` The last bear-market close before it was ${longDate(r.last_bear_before)}, before option data starts.` : ''}{' '}
            Results in a long decline could be much worse.
          </span>
        </Note>
        </div>
      )}
      {(r.spy_error || r.regime_error) && <p className="mt-2 text-xs text-muted">Partly unavailable: {r.spy_error || r.regime_error}</p>}
    </Card>
  )
}
