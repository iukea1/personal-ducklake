import { useMemo, type ReactNode } from 'react'
import { useStore } from '../../store'
import { useRunBaselineId, useRunById, useTweak } from '../../tweakStore'
import { isPf } from '../../lib/portfolio'
import { int, money, num, pct, smoney, spct } from '../../lib/format'
import type { AnyRun, Mode } from '../../types'
import { Icon, cx } from '../ui'
import { sweepAround } from './actions'
import { diffOptions, diffPortfolio, sweepParamLabel } from './diff'
import { SweepIcon } from './DiffChips'

type Better = 'up' | 'down' | 'none'

interface Row {
  label: string
  value: string
  delta: string | null
  /** which direction is an improvement */
  better: Better
  diff: number | null
}

const isNum = (x: unknown): x is number => typeof x === 'number' && Number.isFinite(x)
const d = (a: number | null | undefined, b: number | null | undefined) => (isNum(a) && isNum(b) ? a - b : null)
const pp = (x: number | null, digits = 2) =>
  x === null ? null : `${x > 0 ? '+' : x < 0 ? '−' : '±'}${Math.abs(x * 100).toFixed(digits)} pp`
const signed = (x: number | null, f: (v: number) => string) =>
  x === null ? null : `${x > 0 ? '+' : x < 0 ? '−' : '±'}${f(Math.abs(x))}`

function rows(run: AnyRun, base: AnyRun): Row[] {
  const s = run.stats
  const b = base.stats
  const eq = d(s.final_equity, b.final_equity)
  const eqPct = isNum(s.final_equity) && isNum(b.final_equity) && b.final_equity ? s.final_equity / b.final_equity - 1 : null
  return [
    {
      label: 'Final equity', value: money(s.final_equity), better: 'up', diff: eq,
      delta: eq === null ? null : `${smoney(eq).replace('-', '−')}${eqPct === null ? '' : ` (${spct(eqPct, 1).replace('-', '−')})`}`,
    },
    { label: 'CAGR', value: spct(s.cagr), better: 'up', diff: d(s.cagr, b.cagr), delta: pp(d(s.cagr, b.cagr)) },
    // drawdowns are negative: a smaller loss (a positive difference) is better
    { label: 'Max drawdown', value: pct(s.max_drawdown, 1), better: 'up', diff: d(s.max_drawdown, b.max_drawdown), delta: pp(d(s.max_drawdown, b.max_drawdown), 1) },
    // net of the T-bill when both runs carry it (runs saved before 2026-12-05 have only the rf = 0 Sharpe)
    s.sharpe_excess != null && b.sharpe_excess != null
      ? { label: 'Sharpe (net)', value: num(s.sharpe_excess), better: 'up', diff: d(s.sharpe_excess, b.sharpe_excess), delta: signed(d(s.sharpe_excess, b.sharpe_excess), (v) => num(v)) }
      : { label: 'Sharpe (rf 0)', value: num(s.sharpe), better: 'up', diff: d(s.sharpe, b.sharpe), delta: signed(d(s.sharpe, b.sharpe), (v) => num(v)) },
    { label: 'Trades', value: int(s.trades ?? 0), better: 'none', diff: d(s.trades ?? 0, b.trades ?? 0), delta: signed(d(s.trades ?? 0, b.trades ?? 0), (v) => int(v)) },
    { label: 'Win rate', value: pct(s.win_rate, 0), better: 'up', diff: d(s.win_rate, b.win_rate), delta: pp(d(s.win_rate, b.win_rate), 1) },
  ]
}

function Delta({ r }: { r: Row }) {
  if (r.delta === null) return <span className="text-faint">n/a</span>
  const zero = r.diff === null || Math.abs(r.diff) < 1e-12
  if (zero) return <span className="text-faint">no change</span>
  const good = r.better === 'none' ? null : (r.diff! > 0) === (r.better === 'up')
  return (
    <span className={cx('inline-flex items-center gap-0.5', good === null ? 'text-muted' : good ? 'text-pos' : 'text-neg')}>
      {good !== null && <span aria-hidden="true">{good ? '▲' : '▼'}</span>}
      <span>{r.delta}</span>
      {good !== null && <span className="sr-only">{good ? ' (better)' : ' (worse)'}</span>}
    </span>
  )
}

/** The displayed run's key stats with the change vs the baseline it ran against, plus Compare and Sweep. */
export function ResultDeltas({ mode, run }: { mode: Mode; run: AnyRun }) {
  const meta = useStore((s) => s.meta)
  const baseId = useRunBaselineId(mode, run.id)
  const base = useRunById(baseId)
  const openCompare = useTweak((s) => s.openCompare)
  const pinned = useTweak((s) => s.pinned[mode] === baseId)

  const sweeps = useMemo(() => {
    if (!meta || !base) return []
    const items =
      isPf(run) && isPf(base)
        ? diffPortfolio(meta, base.config, run.config)
        : !isPf(run) && !isPf(base)
          ? diffOptions(meta, base.config, run.config)
          : []
    return items.filter((i) => i.sweepParam)
  }, [meta, base, run])

  if (!base || isPf(base) !== isPf(run)) return null
  const rs = rows(run, base)
  return (
    <section aria-label="Change vs baseline" className="rounded-xl border border-line bg-panel-2 px-3 py-2.5">
      <div className="mb-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs">
        <span className="text-faint">vs {pinned ? 'pinned baseline' : 'previous run'}</span>
        <span className="min-w-0 flex-1 truncate font-medium text-fg">{base.label}</span>
        {sweeps.map((it) => (
          <button
            key={it.id}
            type="button"
            onClick={() => sweepAround(mode, it.sweepParam!, it.value, false)}
            title={`Sweep ${sweepParamLabel(it.sweepParam!)} around ${it.to} on this run's settings`}
            className="inline-flex min-h-8 items-center gap-1 rounded-md px-2 text-accent hover:bg-accent-soft"
          >
            <SweepIcon /> Sweep {it.label.replace(/^Overlay · /, '')}
          </button>
        ))}
        <button
          type="button"
          onClick={() => openCompare([base.id, run.id])}
          className="inline-flex min-h-8 items-center gap-1 rounded-md border border-line bg-raised px-2.5 text-fg hover:bg-line"
        >
          <Icon name="compare" className="size-3.5" /> Compare
        </button>
      </div>
      <dl className="grid grid-cols-2 gap-x-4 gap-y-2 sm:grid-cols-3 xl:grid-cols-6">
        {rs.map((r) => (
          <Cell key={r.label} label={r.label} value={r.value}>
            <Delta r={r} />
          </Cell>
        ))}
      </dl>
    </section>
  )
}

function Cell({ label, value, children }: { label: string; value: string; children: ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="truncate text-[11px] font-medium tracking-wide text-faint uppercase">{label}</dt>
      <dd className="flex flex-wrap items-baseline gap-x-2 text-sm tabular-nums">
        <span className="font-semibold text-fg">{value}</span>
        <span className="text-xs">{children}</span>
      </dd>
    </div>
  )
}
