import type { Config, Mode, PfRequest } from '../../types'
import { Icon } from '../ui'
import { revertAll, revertItem, sweepAround } from './actions'
import type { DiffItem } from './diff'

/** One chip per changed field ("Take profit 50% → 70%"): click to revert it; "Sweep" sweeps it around the draft. */
export function DiffChips({
  mode,
  base,
  items,
  canSweep,
}: {
  mode: Mode
  base: Config | PfRequest
  items: DiffItem[]
  /** sweeps show in the results' Sweep tab, so they need a run on screen */
  canSweep: boolean
}) {
  if (!items.length) return null
  return (
    <div className="flex flex-wrap items-center gap-1.5" aria-label="Changes since the baseline">
      {items.map((it) => (
        <span key={it.id} className="fade-in inline-flex max-w-full items-stretch overflow-hidden rounded-full border border-warn/40 bg-warn/10 text-xs">
          <button
            type="button"
            onClick={() => revertItem(mode, base, it)}
            title={`Revert ${it.label} to ${it.from}`}
            aria-label={`${it.label} changed from ${it.from} to ${it.to}. Revert to ${it.from}`}
            className="group inline-flex min-h-8 min-w-0 items-center gap-1.5 pr-2 pl-3 text-fg hover:bg-warn/20"
          >
            <span className="truncate">
              <span className="font-medium">{it.label}</span>{' '}
              <span className="text-muted tabular-nums">{it.from}</span>
              <span className="px-1 text-faint" aria-hidden="true">→</span>
              <span className="tabular-nums">{it.to}</span>
            </span>
            <Icon name="reset" className="size-3 shrink-0 text-faint group-hover:text-fg" />
          </button>
          {canSweep && it.sweepParam && (
            <button
              type="button"
              onClick={() => sweepAround(mode, it.sweepParam!, it.value, true)}
              title={`Sweep ${it.label} around ${it.to} (your current settings)`}
              aria-label={`Sweep ${it.label}`}
              className="inline-flex min-h-8 items-center gap-1 border-l border-warn/30 px-2 text-accent hover:bg-accent-soft"
            >
              <SweepIcon />
              <span>Sweep</span>
            </button>
          )}
        </span>
      ))}
      {items.length > 1 && (
        <button
          type="button"
          onClick={() => revertAll(mode, base)}
          className="inline-flex min-h-8 items-center gap-1 rounded-full px-2.5 text-xs text-accent hover:bg-accent-soft"
        >
          <Icon name="reset" className="size-3" /> Revert all
        </button>
      )}
    </div>
  )
}

export function SweepIcon({ className = 'size-3' }: { className?: string }) {
  return (
    <svg viewBox="0 0 24 24" className={className} fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" aria-hidden="true">
      <path d="M4 20V14M9 20V8M14 20V11M19 20V4" />
    </svg>
  )
}
