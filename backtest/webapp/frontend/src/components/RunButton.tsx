import { useEffect, useState } from 'react'
import { useStore } from '../store'
import { monthYear } from '../lib/format'
import { holdingsString, overlayWhat, sumWeights } from '../lib/portfolio'
import { cx, Icon, Spinner } from './ui'

export function useElapsed(since: number, active: boolean) {
  const [now, setNow] = useState(Date.now())
  useEffect(() => {
    if (!active) return
    const t = setInterval(() => setNow(Date.now()), 250)
    return () => clearInterval(t)
  }, [active])
  return active ? Math.max(0, (now - since) / 1000) : 0
}

/** What the run button runs in the active mode: title, date range, readiness. */
function useRunTarget() {
  const mode = useStore((s) => s.mode)
  const config = useStore((s) => s.config)
  const ticker = useStore((s) => s.ticker)
  const pf = useStore((s) => s.pf)
  const overlay = useStore((s) => s.overlay)
  const overlayOn = useStore((s) => s.overlayOn)
  const opt = {
    running: useStore((s) => s.running),
    since: useStore((s) => s.runSince),
    run: useStore((s) => s.runBacktest),
    label: useStore((s) => s.label),
    setLabel: useStore((s) => s.setLabel),
  }
  const port = {
    running: useStore((s) => s.pfRunning),
    since: useStore((s) => s.pfRunSince),
    run: useStore((s) => s.runPortfolio),
    label: useStore((s) => s.pfLabel),
    setLabel: useStore((s) => s.setPfLabel),
  }
  if (mode === 'portfolio' && pf) {
    const over = sumWeights(pf) > 1 + 1e-6
    const empty = !pf.holdings.length && !overlayOn
    return {
      ...port,
      title: `${holdingsString(pf, 3)}${overlayOn && overlay ? ` + ${['Covered call', 'Collar'].includes(overlay.structure) ? overlayWhat(overlay) : `${overlay.ticker} overlay`}` : ''}`,
      range: `${monthYear(pf.start)} → ${monthYear(pf.end)}`,
      ready: !over && !empty,
      why: over ? 'Weights add up to more than 100%' : empty ? 'Add a holding or turn on the overlay' : '',
    }
  }
  if (!config) return null
  return {
    ...opt,
    title: `${config.ticker} ${config.structure}`,
    range: `${monthYear(config.start)} → ${monthYear(config.end)}`,
    ready: !!ticker && ticker.ticker === config.ticker,
    why: '',
  }
}

export function RunButton({ compact }: { compact?: boolean }) {
  const t = useRunTarget()
  const secs = useElapsed(t?.since ?? 0, !!t?.running)
  if (!t) return null
  const { running, ready } = t
  const isMac = /Mac|iPhone|iPad/.test(navigator.platform)
  return (
    <div className="flex flex-col gap-2">
      {!compact && (
        <input
          value={t.label}
          onChange={(e) => t.setLabel(e.target.value)}
          placeholder="Run label (optional)"
          aria-label="Run label"
          className="h-9 w-full rounded-md border border-line bg-panel-2 px-2.5 text-sm text-fg placeholder:text-faint outline-none focus:border-accent"
          onKeyDown={(e) => e.key === 'Enter' && !running && ready && t.run()}
        />
      )}
      <button
        type="button"
        onClick={() => t.run()}
        disabled={running || !ready}
        title={t.why || undefined}
        className={cx(
          'relative flex min-h-12 w-full items-center gap-2.5 overflow-hidden rounded-lg px-4 text-left font-semibold shadow-sm transition-colors duration-150',
          'bg-accent text-on-accent hover:bg-accent-strong disabled:cursor-not-allowed',
          !ready && !running && 'opacity-60',
        )}
      >
        {running ? <Spinner className="size-4 shrink-0" /> : <Icon name="play" className="size-4 shrink-0" />}
        {running ? (
          <span className="min-w-0 flex-1 truncate text-sm">Running… {secs.toFixed(0)}s</span>
        ) : (
          <span className="flex min-w-0 flex-1 flex-col leading-tight" title={`Run · ${t.title} · ${t.range}`}>
            <span className="truncate text-sm">Run · {t.title}</span>
            <span className="truncate text-xs font-medium opacity-75">{t.why || t.range}</span>
          </span>
        )}
        {!running && !compact && (
          <kbd className="hidden shrink-0 rounded border border-on-accent/30 px-1.5 text-[10px] font-medium opacity-80 sm:inline">
            {isMac ? '⌘' : 'Ctrl'} ↵
          </kbd>
        )}
        {running && <span className="indeterminate absolute right-0 bottom-0 left-0 h-0.5 bg-on-accent/20" />}
      </button>
    </div>
  )
}
