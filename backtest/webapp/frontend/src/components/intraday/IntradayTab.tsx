import { useEffect, useState } from 'react'
import { ApiError } from '../../api'
import { pct } from '../../lib/format'
import type { BaseRun } from '../../types'
import { Banner, Card, CardHeader, cx, Select, Skeleton } from '../ui'
import { intradayApi, optionsConfig, type Coverage } from './api'
import { ExcursionsPanel } from './ExcursionsPanel'
import { TimeOfDayPanel } from './TimeOfDayPanel'
import { TradePathView } from './TradeIntraday'

/* The Intraday tab (options and portfolio results): minute-bar coverage of the run's underlyings, MAE / MFE of every
   trade (click a point for its minute path), and the time-of-day grid. Data: webapp/intraday_api.py. */

export function IntradayTab({ run }: { run: BaseRun }) {
  const [cov, setCov] = useState<Coverage | null>(null)
  const [covErr, setCovErr] = useState<string | null>(null)
  const [sel, setSel] = useState<number | null>(null)
  useEffect(() => {
    const ac = new AbortController()
    setCov(null)
    setCovErr(null)
    intradayApi
      .coverage(run.id, ac.signal)
      .then(setCov)
      .catch((e) => {
        if ((e as Error).name !== 'AbortError') setCovErr(e instanceof ApiError ? e.message : String(e))
      })
    return () => ac.abort()
  }, [run.id])
  const oc = optionsConfig(run)
  if (!oc) return <Card className="p-6 text-center text-sm text-muted">No options overlay: nothing trades intraday.</Card>
  const ids = [...new Set(run.trades.map((t) => t.id))]
  return (
    <div className="flex flex-col gap-4">
      {covErr ? <Banner tone="error">Minute coverage failed: {covErr}</Banner> : <CoverageCard cov={cov} fill={String(oc.fill_resolution ?? 'daily')} />}
      {run.trades.length > 0 && <ExcursionsPanel run={run} selected={sel} onSelect={setSel} />}
      {run.trades.length > 0 && (
        <Card>
          <CardHeader
            title="Trade path"
            sub="Position P&L per minute from the entry fill to the exit fill; click a point in the scatter or pick a trade"
            right={
              <Select
                label="Trade"
                className="w-56"
                value={String(sel ?? '')}
                onChange={(v) => setSel(v ? Number(v) : null)}
                options={[{ value: '', label: 'Pick a trade…' }, ...ids.map((id) => {
                  const t = run.trades.find((x) => x.id === id)!
                  return { value: String(id), label: `#${id} ${t.entry_date} ${t.legs}` }
                })]}
              />
            }
          />
          <div className="px-4 pb-4">
            {sel === null ? <p className="text-sm text-muted">No trade selected.</p> : <TradePathView key={sel} run={run} tid={sel} />}
          </div>
        </Card>
      )}
      <TimeOfDayPanel key={`${run.id}-${cov ? 'c' : 'n'}`} run={run} cov={cov} />
    </div>
  )
}

function CoverageCard({ cov, fill }: { cov: Coverage | null; fill: string }) {
  if (!cov) return <Skeleton className="h-[86px]" />
  const months = cov.months
  return (
    <Card className="px-4 py-3">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <div className="text-sm font-semibold text-fg">
          Minute bars for {cov.roots.join(', ') || 'this run'}: {cov.minute_sessions} of {cov.sessions} sessions in the run's range ({pct(cov.pct, 0)})
        </div>
        <div className="text-xs text-muted">
          {fill === 'minute' ? 'this run filled on 1-minute bars' : 'this run filled at the daily close'} · gold tables:{' '}
          option_intraday_daily {cov.gold.option_intraday_daily ? 'live' : 'not built (aggregated on the fly)'}, stock_bars_1h{' '}
          {cov.gold.stock_bars_1h ? 'live' : 'not built (5/15-min from minutes)'}
        </div>
      </div>
      <div className="mt-2 flex gap-px overflow-x-auto no-scrollbar" role="img" aria-label="minute bar coverage by month">
        {months.map((m) => (
          <div
            key={m.month}
            title={`${m.month}: ${m.minute_sessions} of ${m.sessions} sessions with 1-minute bars`}
            className={cx('h-4 min-w-3 flex-1 rounded-[2px]', m.pct >= 0.95 ? 'bg-accent' : m.pct > 0 ? 'bg-warn' : 'bg-raised')}
          />
        ))}
      </div>
      <div className="mt-1 flex justify-between text-[11px] text-faint">
        <span>{months[0]?.month}</span>
        <span>
          loaded {cov.first_minute_session ?? '—'} → {cov.last_minute_session ?? '—'} (the backfill loads newest months first)
        </span>
        <span>{months.at(-1)?.month}</span>
      </div>
    </Card>
  )
}
