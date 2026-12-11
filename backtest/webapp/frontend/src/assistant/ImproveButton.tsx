import { cx, Icon, Spinner } from '../components/ui'
import type { Mode } from '../types'
import { useAssistant } from './store'

/** "Improve vs SPY" on a results header. Shows progress while this run's improve is going. */
export function ImproveButton({ runId, kind, label }: { runId: string; kind: Mode; label: string }) {
  const openImprove = useAssistant((s) => s.openImprove)
  const imp = useAssistant((s) => s.imp)
  const hasSet = useAssistant((s) => !!s.sets[runId])
  const mine = imp?.runId === runId
  const running = mine && imp?.phase === 'running'
  const st = mine ? imp?.status : null
  return (
    <button
      type="button"
      onClick={() => openImprove(runId, kind, label)}
      title={hasSet ? 'Open the last improve result for this run' : 'Test playbook variants of this run and rank them against SPY'}
      className={cx(
        'inline-flex min-h-10 shrink-0 items-center gap-1.5 rounded-lg border px-3 text-sm transition-colors sm:min-h-9',
        'border-accent/40 bg-accent-soft text-fg hover:border-accent',
      )}
    >
      {running ? <Spinner className="size-3.5 text-accent" /> : <Icon name="spark" className="size-3.5 text-accent" />}
      {running && st?.total ? (
        <span className="tabular-nums">
          Improving {st.done}/{st.total}
        </span>
      ) : (
        <span>
          Improve vs SPY{hasSet && !running ? <span className="ml-1 text-xs text-muted">· result</span> : null}
        </span>
      )}
    </button>
  )
}
