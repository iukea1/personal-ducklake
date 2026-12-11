import { Answer } from '../lenses/Answer'
import { Audit } from '../lenses/Audit'
import { Breakdown } from '../lenses/Breakdown'
import { Compare } from '../lenses/Compare'
import { ButtonLink, ErrorBox, Loading, Tabs } from '../components/ui'
import { api, cached } from '../lib/api'
import { longDate } from '../lib/format'
import { Link } from '../lib/router'
import { useAsync } from '../lib/useAsync'
import type { Context, Run } from '../lib/types'

export type Lens = 'answer' | 'breakdown' | 'audit' | 'compare'
export const LENSES: { id: Lens; label: string; hint: string }[] = [
  { id: 'answer', label: 'Answer', hint: 'the result' },
  { id: 'breakdown', label: 'Breakdown', hint: 'the detail' },
  { id: 'audit', label: 'Audit', hint: 'the proof' },
  { id: 'compare', label: 'Compare', hint: 'the variants' },
]

/** "Options only: NVDA Iron condor", "Shares + covered calls on holdings", "Shares only". */
function kindText(r: Run): string {
  const cfg = r.config as Record<string, unknown>
  if (r.kind === 'portfolio') {
    const o = cfg.options as Record<string, unknown> | null
    if (!o) return 'Shares only'
    const s = String(o.structure)
    const onHoldings = s === 'Covered call' || s === 'Collar' || (s === 'Short put' && (o.put_underlyings ?? 'none') !== 'none')
    return `Shares + ${onHoldings ? `${s.toLowerCase()}s on the holdings` : `${o.ticker} ${s.toLowerCase()}`}`
  }
  return `Options only: ${cfg.ticker} ${cfg.structure}`
}

export function isLens(x: string | null): x is Lens {
  return !!x && LENSES.some((l) => l.id === x)
}

/** One saved run in the three lenses plus Compare. Lens and trade are controlled by the caller (URL or demo). */
export function RunView({
  id,
  lens,
  onLens,
  trade,
  onTrade,
}: {
  id: string
  lens: Lens
  onLens: (l: Lens) => void
  trade: number | null
  onTrade: (id: number) => void
}) {
  const run = useAsync<Run>(id, () => cached(`run:${id}`, () => api.run(id)))
  const ctx = useAsync<Context>(id, () => cached(`ctx:${id}`, () => api.context(id)))
  if (run.error || ctx.error) return <ErrorBox error={run.error || ctx.error || ''} />
  if (!run.data || !ctx.data) return <Loading what="Loading the run" />
  const r = run.data
  const c = ctx.data
  return (
    <div>
      <div className="mb-4">
        <p className="text-sm text-muted">
          <Link to="/app/runs" className="inline-block py-2 text-accent-ink underline underline-offset-2">
            All runs
          </Link>
          <span aria-hidden> / </span>
          <span className="num">{r.id}</span>
        </p>
        <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2">
          <h1 className="min-w-0 text-2xl font-bold leading-tight tracking-tight sm:text-3xl">{r.label || r.id}</h1>
          <ButtonLink to={`/app/advanced?from=${encodeURIComponent(r.id)}`} variant="secondary" className="shrink-0">
            Edit this run
          </ButtonLink>
        </div>
        <p className="num mt-1 text-sm text-muted">
          {kindText(r)} · {longDate(c.brief.start)} to {longDate(c.brief.end)} · saved{' '}
          {longDate(r.created_at.slice(0, 10))} · lake snapshot {r.lake_snapshot ?? '—'}
        </p>
        {!!r.warnings?.length && <p className="mt-1 text-sm text-warn">{r.warnings.join(' ')}</p>}
      </div>
      <div className="sticky top-0 z-30 -mx-4 mb-4 bg-white/95 px-4 py-2 backdrop-blur sm:mx-0 sm:px-0" data-tour="lenses">
        <Tabs tabs={LENSES} value={lens} onChange={onLens} label="Result lens" />
      </div>
      <div role="tabpanel" id={`panel-${lens}`} aria-labelledby={`tab-${lens}`}>
        {lens === 'answer' && <Answer run={r} ctx={c} />}
        {lens === 'breakdown' && (
          <Breakdown
            run={r}
            ctx={c}
            onAudit={(t) => {
              onTrade(t)
              onLens('audit')
            }}
          />
        )}
        {lens === 'audit' && <Audit run={r} trade={trade} onTrade={onTrade} />}
        {lens === 'compare' && <Compare runId={r.id} />}
      </div>
    </div>
  )
}
