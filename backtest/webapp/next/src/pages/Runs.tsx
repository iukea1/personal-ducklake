import { useState } from 'react'
import { ErrorBox, Hypo, Loading, Table, td, tdR, th, thR } from '../components/ui'
import { api } from '../lib/api'
import { pct, shortDate, spct } from '../lib/format'
import { Link } from '../lib/router'
import { useAsync } from '../lib/useAsync'
import type { RunSummary } from '../lib/types'

export function RunsPage() {
  return (
    <div>
      <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
        <h1 className="text-3xl font-bold tracking-tight">Runs</h1>
        <Hypo />
      </div>
      <RunsTable />
    </div>
  )
}

export function RunsTable({ limit }: { limit?: number }) {
  const r = useAsync<RunSummary[]>('runs', () => api.runs())
  const [q, setQ] = useState('')
  const [mine, setMine] = useState(false)
  if (r.loading) return <Loading what="Loading runs" />
  if (r.error) return <ErrorBox error={r.error} />
  const needle = q.trim().toLowerCase()
  let rows = (r.data ?? []).filter((x) => (!mine || x.origin !== 'assistant') && (!needle || `${x.label} ${x.ticker} ${x.structure} ${x.holdings ?? ''} ${x.id}`.toLowerCase().includes(needle)))
  const total = rows.length
  if (limit) rows = rows.slice(0, limit)
  return (
    <div>
      {!limit && (
        <div className="mb-3 flex flex-wrap items-end gap-3">
          <label className="grid gap-1 text-sm font-semibold">
            Search
            <input
              type="search"
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder="SPY, covered call, a run id"
              className="min-h-11 w-72 max-w-full rounded-lg border border-rule px-3 text-[15px] font-normal"
            />
          </label>
          <label className="inline-flex min-h-11 items-center gap-2 text-sm">
            <input type="checkbox" checked={mine} onChange={(e) => setMine(e.target.checked)} className="h-5 w-5 accent-accent" />
            Hide assistant variants
          </label>
          <span className="pb-3 text-sm text-muted">{total} runs</span>
        </div>
      )}
      <Table label="Saved runs">
        <thead>
          <tr>
            <th className={th}>Run</th>
            <th className={th}>Window</th>
            <th className={thR}>Return</th>
            <th className={thR}>Max drawdown</th>
            <th className={thR}>Trades</th>
            <th className={th}>Saved</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((x) => (
            <tr key={x.id}>
              <td className={td}>
                <Link to={`/app/run/${x.id}?lens=answer`} className="inline-block max-w-[18rem] truncate py-2 align-middle font-semibold text-accent-ink underline underline-offset-2 sm:max-w-md">
                  {x.label || x.id}
                </Link>
                <span className="block text-xs text-muted">
                  {x.kind === 'portfolio' ? `${x.holdings ?? 'cash'}${x.structure ? ` + ${x.structure}` : ''}` : `${x.ticker} ${x.structure}`}
                </span>
              </td>
              <td className={td}>
                {shortDate(x.start)} to {shortDate(x.end)}
              </td>
              <td className={`${tdR} ${(x.total_return ?? 0) >= 0 ? 'text-gain' : 'text-loss'}`}>{spct(x.total_return, 1)}</td>
              <td className={`${tdR} text-loss`}>{pct(x.max_drawdown, 1)}</td>
              <td className={tdR}>{x.trades ?? '—'}</td>
              <td className={td}>{shortDate(x.created_at?.slice(0, 10))}</td>
            </tr>
          ))}
        </tbody>
      </Table>
    </div>
  )
}
