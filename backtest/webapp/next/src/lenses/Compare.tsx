import { useMemo } from 'react'
import { Card, ErrorBox, H2, Hypo, Loading, Note, Table, td, tdR, th, thR } from '../components/ui'
import { EChart, useIsPhone } from '../components/EChart'
import { compareOption } from '../lib/charts'
import { pct, num, shortDate, spct } from '../lib/format'
import { api, cached } from '../lib/api'
import { Link, navigate } from '../lib/router'
import { useAsync } from '../lib/useAsync'
import type { Compare as CompareT } from '../lib/types'

export function Compare({ runId }: { runId: string }) {
  const phone = useIsPhone()
  const c = useAsync<CompareT>(runId, () => cached(`compare:${runId}`, () => api.compare(runId)))
  const opt = useMemo(() => (c.data ? compareOption(c.data.runs, c.data.bench, phone) : {}), [c.data, phone])
  if (c.loading) return <Loading what="Finding the other versions of this plan" />
  if (c.error) return <ErrorBox error={c.error} />
  const d = c.data
  if (!d) return null
  const rows = [...d.runs].sort((a, b) => (b.total_return ?? -9) - (a.total_return ?? -9))
  const rank = rows.findIndex((r) => r.this) + 1
  return (
    <div className="grid gap-4">
      <Card tour="compare">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-[17px] font-semibold">Every version of this plan we tested</h2>
          <Hypo />
        </div>
        <p className="mb-3 text-sm text-muted">
          Same holdings, structure and window: {d.tested} run{d.tested === 1 ? '' : 's'}. Up and to the left is better (more return, smaller drawdown). Select a
          point to open that run.
        </p>
        <EChart
          option={opt}
          height={phone ? 280 : 360}
          label={`Scatter of ${d.tested} variants: total return against worst drawdown, with ${d.bench.symbol} buy-and-hold`}
          onClick={(p) => {
            const id = (p.data as { id?: string } | undefined)?.id
            if (id) navigate(`/app/run/${id}?lens=answer`)
          }}
        />
        <div className="mt-3">
          {d.tested > 1 ? (
            <Note tone="warn">
              <span className="text-warn">
                <b>Caution: many tries.</b> {d.tested} versions were tested and {d.beat_bench} finished ahead of {d.bench.symbol}. When you
                pick the best of many backtests, part of its edge is luck that will not repeat. This run ranks {rank} of {d.tested} by
                return; judge it by how the whole cloud behaves, not by its best point.
              </span>
            </Note>
          ) : (
            <Note>
              This is the only saved run of this plan so far. Use “Edit this run” to try nearby settings (deltas, exits, filters); if
              small changes swing the result a lot, the edge is fragile.
            </Note>
          )}
        </div>
      </Card>
      <Card>
        <H2 sub="Sorted by total return.">The variants</H2>
        <Table label="Variants of this plan">
          <thead>
            <tr>
              <th className={th}>Run</th>
              <th className={th}>Made</th>
              <th className={thR}>Return</th>
              <th className={thR}>vs {d.bench.symbol}</th>
              <th className={thR}>Max drawdown</th>
              <th className={thR}>Sharpe</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id} className={r.this ? 'bg-accent-soft' : ''}>
                <td className={td}>
                  {r.this ? (
                    <span className="font-semibold">{r.label ?? r.id} (this run)</span>
                  ) : (
                    <Link to={`/app/run/${r.id}?lens=answer`} className="inline-block py-2 text-accent-ink underline underline-offset-2">
                      {r.label ?? r.id}
                    </Link>
                  )}
                  {r.origin === 'assistant' && <span className="ml-1.5 text-xs text-muted">(assistant)</span>}
                </td>
                <td className={td}>{shortDate(r.created_at.slice(0, 10))}</td>
                <td className={tdR}>{spct(r.total_return, 1)}</td>
                <td className={`${tdR} ${r.beat_bench ? 'text-gain' : 'text-loss'}`}>
                  {r.total_return !== null && r.bench_total_return !== null ? spct(r.total_return - r.bench_total_return, 1) : '—'}
                </td>
                <td className={`${tdR} text-loss`}>{pct(r.max_drawdown, 1)}</td>
                <td className={tdR}>{num(r.sharpe, 2)}</td>
              </tr>
            ))}
            <tr>
              <td className={`${td} font-semibold text-spy`}>{d.bench.symbol} buy-and-hold</td>
              <td className={td} />
              <td className={tdR}>{spct(d.bench.total_return, 1)}</td>
              <td className={tdR} />
              <td className={`${tdR} text-loss`}>{pct(d.bench.max_drawdown, 1)}</td>
              <td className={tdR}>{num(d.bench.sharpe, 2)}</td>
            </tr>
          </tbody>
        </Table>
      </Card>
    </div>
  )
}
