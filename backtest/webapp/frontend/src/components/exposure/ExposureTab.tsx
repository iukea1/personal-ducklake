import type { AnyRun } from '../../types'
import { CapacityCard } from './CapacityCard'
import { GreeksCard } from './GreeksCard'

/* The Exposure tab (options and portfolio results): greeks exposure over time from the audit journal, and the
   capacity curve (the run re-run at increasing capital with volume caps and calibrated impact). */

export function ExposureTab({ run }: { run: AnyRun }) {
  const capital = run.kind === 'portfolio' ? run.config.portfolio.capital : run.config.capital
  const hasOptions = run.kind === 'portfolio' ? !!run.config.options : true
  return (
    <div className="flex flex-col gap-4">
      <GreeksCard runId={run.id} />
      {hasOptions && run.trades.length > 0 ? (
        <CapacityCard runId={run.id} capital={capital} />
      ) : (
        <p className="text-center text-xs text-faint">No option trades in this run: no capacity curve.</p>
      )}
    </div>
  )
}
