import { ButtonLink, ErrorBox, Hypo, Loading } from '../components/ui'
import { api, cached } from '../lib/api'
import { money, monthYear, spct } from '../lib/format'
import { Link } from '../lib/router'
import { useAsync } from '../lib/useAsync'
import type { Goal } from '../lib/types'
import { RunsTable } from './Runs'

export function AppHome() {
  return (
    <div className="grid gap-10">
      <div>
        <h1 className="text-3xl font-bold tracking-tight sm:text-4xl">What do you want your money to do?</h1>
        <p className="mt-2 max-w-2xl text-[15px] text-muted">
          Pick a goal to see how its plan did on real data, or build your own in three questions.
        </p>
        <div className="mt-4 flex flex-wrap gap-2">
          <ButtonLink to="/app/build">Build a plan in three questions</ButtonLink>
          <ButtonLink to="/app/advanced" variant="secondary">
            Advanced builder
          </ButtonLink>
        </div>
        <p className="mt-2 text-sm text-muted">The advanced builder exposes every engine setting: all 18 structures, filters, exits, sizing, costs and portfolios.</p>
      </div>
      <GoalGallery />
      <section aria-labelledby="recent-h">
        <div className="mb-3 flex flex-wrap items-end justify-between gap-2">
          <h2 id="recent-h" className="text-xl font-bold">Recent runs</h2>
          <Link to="/app/runs" className="inline-flex min-h-11 items-center font-semibold text-accent-ink underline underline-offset-2">
            All runs
          </Link>
        </div>
        <RunsTable limit={6} />
      </section>
    </div>
  )
}

export function GoalGallery({ highlight }: { highlight?: string }) {
  const g = useAsync<Goal[]>('goals', () => cached('goals', api.goals))
  if (g.loading) return <Loading what="Loading goals" />
  if (g.error) return <ErrorBox error={g.error} />
  return (
    <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3" aria-label="Goals">
      {(g.data ?? []).map((goal) => (
        <li key={goal.id} data-tour={goal.id === highlight ? 'goal' : undefined} className="flex">
          <GoalCard goal={goal} />
        </li>
      ))}
    </ul>
  )
}

function GoalCard({ goal }: { goal: Goal }) {
  const l = goal.latest
  const q = new URLSearchParams({ goal: goal.id }).toString()
  return (
    <article className="flex w-full flex-col rounded-xl border border-rule bg-white p-4 sm:p-5">
      <h3 className="text-lg font-semibold leading-snug">{goal.title}</h3>
      <p className="mt-1 flex-1 text-[15px] text-muted">{goal.blurb}</p>
      {l ? (
        <div className="mt-3 rounded-lg bg-soft p-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-xs text-muted">
              Latest run: {monthYear(l.start)} to {monthYear(l.end)}
            </span>
            <Hypo />
          </div>
          <p className="num mt-1.5 text-[15px]">
            <b className={l.beat_bench ? 'text-gain' : 'text-loss'}>{spct(l.total_return, 1)}</b>
            <span className="text-muted"> vs {l.bench_symbol} {spct(l.bench_total_return, 1)}</span>
          </p>
          <p className={`num text-sm font-semibold ${l.beat_bench ? 'text-gain' : 'text-loss'}`}>
            {l.beat_bench ? `${money(l.vs_bench)} ahead of ${l.bench_symbol}` : `${money(Math.abs(l.vs_bench ?? 0))} behind ${l.bench_symbol}`}{' '}
            <span className="font-normal text-muted">on {money(l.capital)}</span>
          </p>
        </div>
      ) : (
        <p className="mt-3 rounded-lg border border-dashed border-rule p-3 text-sm text-muted">Not backtested yet. Be the first to run it.</p>
      )}
      <div className="mt-3 flex flex-wrap gap-2">
        {l && (
          <ButtonLink to={`/app/run/${l.id}?lens=answer`} variant="secondary" className="flex-1">
            See the result
          </ButtonLink>
        )}
        <ButtonLink to={`/app/build?${q}`} variant={l ? 'ghost' : 'primary'} className="flex-1">
          {l ? 'Try my version' : 'Build and run it'}
        </ButtonLink>
      </div>
    </article>
  )
}
