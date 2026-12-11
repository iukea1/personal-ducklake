import { useEffect, useState } from 'react'
import { ApiError, req } from '../../api'
import type { BaseRun } from '../../types'
import { Banner, Skeleton } from '../ui'
import type { Anatomy } from './types'
import { Waterfall } from './Waterfall'
import { BpChart } from './BpChart'
import { TradeTimeline } from './TradeTimeline'
import { GuardrailTimeline } from './GuardrailTimeline'
import { UniverseTimeline } from './UniverseTimeline'

/* The Anatomy tab (both run kinds): where the P&L came from, how buying power was used, and what every position,
   guard rail and universe change did over time, all from the run's audit journal (GET /api/runs/{id}/anatomy). */

export function AnatomyTab({ run }: { run: BaseRun & { kind?: string } }) {
  const [data, setData] = useState<Anatomy | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [missing, setMissing] = useState(false)
  const kind = run.kind === 'portfolio' ? 'portfolio' : 'options'
  useEffect(() => {
    let live = true
    setData(null)
    setErr(null)
    setMissing(false)
    req<Anatomy>('GET', `/api/runs/${encodeURIComponent(run.id)}/anatomy`)
      .then((r) => live && setData(r))
      .catch((e: ApiError) => {
        if (!live) return
        if (e.status === 404) setMissing(true)
        else setErr(e.message)
      })
    return () => {
      live = false
    }
  }, [run.id])

  if (missing)
    return (
      <Banner tone="info">
        This run has no audit journal: it was saved before journals existed (or with OPTLAB_JOURNAL=0), so there is
        nothing to take apart. Run its config again to get the Anatomy (waterfall, buying power and timelines).
      </Banner>
    )
  if (err) return <Banner tone="error">{err}</Banner>
  if (!data)
    return (
      <div className="flex flex-col gap-3" aria-busy="true">
        <Skeleton className="h-[420px]" />
        <Skeleton className="h-[360px]" />
      </div>
    )
  return (
    <div className="flex flex-col gap-4">
      {data.journal_ok === false && (
        <Banner tone="warn">The run's journal does not reconcile (see the Journal tab): the waterfall may not add up.</Banner>
      )}
      {data.pricing_note && <Banner tone="info">{data.pricing_note}</Banner>}
      <Waterfall runId={run.id} kind={kind} wf={data.waterfall} />
      <BpChart bp={data.bp} />
      <TradeTimeline run={run} tl={data.trades} />
      <GuardrailTimeline runId={run.id} kind={kind} lanes={data.guardrails.lanes} items={data.guardrails.items} start={data.start} end={data.end} />
      {data.universe && <UniverseTimeline u={data.universe} end={data.end} />}
    </div>
  )
}
