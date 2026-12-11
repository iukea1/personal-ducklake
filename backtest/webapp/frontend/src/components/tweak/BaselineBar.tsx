import { useMemo } from 'react'
import { useStore } from '../../store'
import { useNextBaselineId, useRunById, useTweak } from '../../tweakStore'
import { isPf, pfRequest, runWhat } from '../../lib/portfolio'
import { int, num, pct, spct } from '../../lib/format'
import type { Mode } from '../../types'
import { cx } from '../ui'
import { DiffChips } from './DiffChips'
import { diffOptions, diffPortfolio } from './diff'
import { PinIcon } from './PinButton'

/** The baseline the next run is compared with (pinned, else the last run) and what the builder changed vs it. */
export function BaselineBar({ mode }: { mode: Mode }) {
  const meta = useStore((s) => s.meta)
  const config = useStore((s) => s.config)
  const pf = useStore((s) => s.pf)
  const overlay = useStore((s) => s.overlay)
  const overlayOn = useStore((s) => s.overlayOn)
  const shownId = useStore((s) => (mode === 'portfolio' ? s.pfRun?.id : s.run?.id))
  const pinnedId = useTweak((s) => s.pinned[mode])
  const unpin = useTweak((s) => s.unpin)
  const pin = useTweak((s) => s.pin)
  const baseId = useNextBaselineId(mode)
  const base = useRunById(baseId)

  const items = useMemo(() => {
    if (!meta || !base) return []
    if (mode === 'options') return !isPf(base) && config ? diffOptions(meta, base.config, config) : []
    return isPf(base) && pf ? diffPortfolio(meta, base.config, pfRequest(pf, overlay, overlayOn)) : []
  }, [meta, base, mode, config, pf, overlay, overlayOn])

  if (!base || isPf(base) !== (mode === 'portfolio')) return null
  const pinned = pinnedId === base.id
  const s = base.stats
  return (
    <section
      aria-label="Baseline"
      className={cx('rounded-xl border bg-panel px-3 py-2.5', items.length ? 'border-warn/40' : 'border-line')}
    >
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
        <span
          className={cx(
            'inline-flex shrink-0 items-center gap-1 rounded px-1.5 py-px text-[10px] font-semibold tracking-wide uppercase',
            pinned ? 'bg-accent-soft text-accent' : 'bg-raised text-muted',
          )}
          title={pinned ? 'Pinned: every run is compared with this one' : 'The last run: the next run is compared with it'}
        >
          {pinned && <PinIcon filled className="size-2.5" />}
          {pinned ? 'Pinned baseline' : 'Baseline · last run'}
        </span>
        <span className="min-w-0 flex-1 truncate text-sm text-fg" title={runWhat(base)}>
          <span className="font-medium">{base.label}</span>
        </span>
        <span className="flex flex-wrap gap-x-3 text-xs text-muted tabular-nums [&>span]:whitespace-nowrap">
          <span>CAGR <span className="text-fg">{spct(s.cagr)}</span></span>
          <span>Max DD <span className="text-fg">{pct(s.max_drawdown, 1)}</span></span>
          {s.sharpe_excess !== undefined && s.sharpe_excess !== null ? (
            <span title={`net of the T-bill; ${num(s.sharpe)} at rf = 0`}>Sharpe (net) <span className="text-fg">{num(s.sharpe_excess)}</span></span>
          ) : (
            <span>Sharpe (rf 0) <span className="text-fg">{num(s.sharpe)}</span></span>
          )}
          <span>{int(s.trades ?? 0)} trades</span>
        </span>
        {pinned ? (
          <button type="button" onClick={() => unpin(mode)} className="min-h-8 rounded-md px-2 text-xs text-accent hover:bg-accent-soft">
            Unpin
          </button>
        ) : (
          <button
            type="button"
            onClick={() => pin(mode, base.id)}
            className="inline-flex min-h-8 items-center gap-1 rounded-md px-2 text-xs text-accent hover:bg-accent-soft"
            title="Keep comparing with this run instead of the last one"
          >
            <PinIcon className="size-3" /> Pin
          </button>
        )}
      </div>
      <div className="mt-2">
        {items.length ? (
          <DiffChips mode={mode} base={base.config} items={items} canSweep={!!shownId} />
        ) : (
          <p className="text-xs text-faint">No changes since the baseline. Edit a setting to see what moves.</p>
        )}
      </div>
    </section>
  )
}
