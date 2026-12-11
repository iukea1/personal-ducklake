import { api } from '../../api'

/** "Tear sheet" on a results header: the run's QuantStats HTML report (built on first open, then cached). */
export function TearSheetButton({ runId }: { runId: string }) {
  return (
    <a
      href={api.tearsheetUrl(runId)}
      target="_blank"
      rel="noopener"
      title="QuantStats tear sheet vs the benchmark: extended metrics, drawdowns, monthly returns (opens in a new tab)"
      className="inline-flex min-h-10 shrink-0 items-center gap-1.5 rounded-lg border border-line px-3 text-sm text-fg transition-colors hover:border-accent sm:min-h-9"
    >
      Tear sheet
    </a>
  )
}
