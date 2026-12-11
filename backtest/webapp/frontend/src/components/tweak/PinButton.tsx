import { useTweak } from '../../tweakStore'
import type { Mode } from '../../types'
import { cx } from '../ui'

export function PinIcon({ filled, className = 'size-4' }: { filled?: boolean; className?: string }) {
  return (
    <svg viewBox="0 0 24 24" className={className} fill={filled ? 'currentColor' : 'none'} stroke="currentColor"
      strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M9 3h6l-1 6 4 4H6l4-4zM12 13v8" />
    </svg>
  )
}

/** "Pin as baseline" on a results header; shows "Baseline" (click to unpin) when this run is pinned. */
export function PinButton({ mode, runId }: { mode: Mode; runId: string }) {
  const pinned = useTweak((s) => s.pinned[mode] === runId)
  const pin = useTweak((s) => s.pin)
  const unpin = useTweak((s) => s.unpin)
  return (
    <button
      type="button"
      onClick={() => (pinned ? unpin(mode) : pin(mode, runId))}
      aria-pressed={pinned}
      title={pinned ? 'This run is the pinned baseline: click to unpin (the last run becomes the baseline again)' : 'Compare the next runs with this one'}
      className={cx(
        'inline-flex min-h-9 items-center gap-1.5 rounded-lg border px-3 text-xs transition-colors',
        pinned ? 'border-accent bg-accent-soft text-fg' : 'border-line bg-raised text-fg hover:bg-line',
      )}
    >
      <PinIcon filled={pinned} className={cx('size-3.5', pinned && 'text-accent')} />
      {pinned ? 'Pinned baseline' : 'Pin as baseline'}
    </button>
  )
}

/** The icon-only pin toggle for a Runs drawer row. */
export function PinRunButton({ mode, runId, label }: { mode: Mode; runId: string; label: string }) {
  const pinned = useTweak((s) => s.pinned[mode] === runId)
  const pin = useTweak((s) => s.pin)
  const unpin = useTweak((s) => s.unpin)
  return (
    <button
      type="button"
      onClick={() => (pinned ? unpin(mode) : pin(mode, runId))}
      aria-pressed={pinned}
      aria-label={pinned ? `Unpin ${label} as baseline` : `Pin ${label} as baseline`}
      title={pinned ? 'Pinned baseline: click to unpin' : 'Pin as baseline'}
      className={cx(
        'flex size-10 items-center justify-center rounded-md hover:bg-raised',
        pinned ? 'text-accent' : 'text-faint hover:text-fg',
      )}
    >
      <PinIcon filled={pinned} />
    </button>
  )
}
