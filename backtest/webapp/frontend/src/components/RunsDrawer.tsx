import { useEffect, useMemo, useState } from 'react'
import { api } from '../api'
import { useStore } from '../store'
import { monthYear, num, pct, relTime, shortDate, signClass, smoney, spct } from '../lib/format'
import { benchName, isPf, runCapital, runStartEnd, runWhat } from '../lib/portfolio'
import type { AnyRun, RunSummary } from '../types'
import { axisStyle, baseOption, EChart, useIsPhone, usePalette, type ChartOption } from './EChart'
import { Banner, Button, cx, Icon, Spinner } from './ui'
import { useAssistant } from '../assistant/store'
import { useTweak } from '../tweakStore' // tweak loop
import { PinRunButton } from './tweak/PinButton' // tweak loop

const MAX_COMPARE = 5

export function RunsDrawer() {
  const open = useStore((s) => s.drawerOpen)
  const setDrawer = useStore((s) => s.setDrawer)
  const runs = useStore((s) => s.runs)
  const runsLoading = useStore((s) => s.runsLoading)
  const fetchRuns = useStore((s) => s.fetchRuns)
  const loadRun = useStore((s) => s.loadRun)
  const deleteRun = useStore((s) => s.deleteRun)
  const current = useStore((s) => s.run?.id)
  const sets = useAssistant((s) => s.sets)
  const openImproveSet = useAssistant((s) => s.openImproveSet)
  const openSetById = useAssistant((s) => s.openSetById)
  const [sel, setSel] = useState<string[]>([])
  const [confirm, setConfirm] = useState<string | null>(null)
  const [compare, setCompare] = useState<AnyRun[] | null>(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)

  useEffect(() => {
    if (open) void fetchRuns()
  }, [open, fetchRuns])

  // tweak loop: "Compare" on the result deltas opens this compare view for the run and its baseline
  const compareIds = useTweak((s) => s.compareIds)
  useEffect(() => {
    if (!compareIds) return
    useTweak.getState().clearCompare()
    Promise.all(compareIds.map((id) => api.run(id))).then(setCompare, (e: Error) => setErr(e.message))
  }, [compareIds])

  useEffect(() => {
    if (!open) return
    const fn = (e: KeyboardEvent) => e.key === 'Escape' && (compare ? setCompare(null) : setDrawer(false))
    window.addEventListener('keydown', fn)
    return () => window.removeEventListener('keydown', fn)
  }, [open, compare, setDrawer])

  const toggle = (id: string) =>
    setSel(sel.includes(id) ? sel.filter((x) => x !== id) : sel.length >= MAX_COMPARE ? sel : [...sel, id])

  const startCompare = async () => {
    setBusy(true)
    setErr(null)
    try {
      setCompare(await Promise.all(sel.map((id) => api.run(id))))
    } catch (e) {
      setErr((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className={cx('fixed inset-0 z-50', !open && 'pointer-events-none')} aria-hidden={!open}>
      <div
        className={cx('absolute inset-0 bg-black/50 transition-opacity duration-200', open ? 'opacity-100' : 'opacity-0')}
        onClick={() => setDrawer(false)}
      />
      <aside
        role="dialog"
        aria-modal="true"
        aria-label="Runs"
        className={cx(
          'absolute top-0 right-0 bottom-0 flex w-full flex-col border-l border-line bg-panel shadow-card transition-[transform,max-width] duration-200 ease-out',
          compare ? 'max-w-[960px]' : 'max-w-[460px]',
          open ? 'translate-x-0' : 'translate-x-full',
        )}
      >
        <div className="flex h-14 shrink-0 items-center gap-2 border-b border-line px-3">
          {compare ? (
            <button type="button" onClick={() => setCompare(null)} className="flex min-h-10 items-center gap-1 rounded-md px-2 text-sm text-muted hover:text-fg">
              <Icon name="chev" className="size-4 rotate-90" /> Runs
            </button>
          ) : (
            <h2 className="px-1 text-sm font-semibold text-fg">
              Runs <span className="font-normal text-faint">{runs.length}</span>
            </h2>
          )}
          {runsLoading && <Spinner className="size-3.5 text-faint" />}
          <button
            type="button"
            onClick={() => setDrawer(false)}
            aria-label="Close runs"
            className="ml-auto flex size-10 items-center justify-center rounded-md text-muted hover:bg-raised hover:text-fg"
          >
            <Icon name="close" />
          </button>
        </div>

        {compare ? (
          <Compare runs={compare} />
        ) : (
          <>
            <div className="min-h-0 flex-1 overflow-y-auto">
              {err && (
                <div className="p-3">
                  <Banner tone="error">{err}</Banner>
                </div>
              )}
              {runs.length === 0 && !runsLoading && (
                <p className="p-6 text-center text-sm text-muted">No saved runs yet. Every backtest is saved here.</p>
              )}
              <ul className="divide-y divide-line">
                {runs.map((r) => {
                  const checked = sel.includes(r.id)
                  return (
                    <li key={r.id} className={cx('flex items-stretch', r.id === current && 'bg-accent-soft')}>
                      <label className="flex w-12 shrink-0 cursor-pointer items-center justify-center" title="Select to compare">
                        <input
                          type="checkbox"
                          checked={checked}
                          disabled={!checked && sel.length >= MAX_COMPARE}
                          onChange={() => toggle(r.id)}
                          className="peer sr-only"
                          aria-label={`Compare ${r.label}`}
                        />
                        <span
                          className={cx(
                            'flex size-[18px] items-center justify-center rounded border transition-colors peer-focus-visible:ring-2 peer-focus-visible:ring-accent peer-disabled:opacity-40',
                            checked ? 'border-accent bg-accent text-on-accent' : 'border-line-strong bg-panel-2',
                          )}
                        >
                          {checked && <Icon name="check" className="size-3.5" />}
                        </span>
                      </label>
                      <button
                        type="button"
                        onClick={() => {
                          void loadRun(r.id)
                          setDrawer(false)
                        }}
                        className="min-w-0 flex-1 py-3 pr-2 text-left hover:opacity-90"
                      >
                        <div className="flex items-baseline justify-between gap-2">
                          <span className="truncate text-sm font-medium text-fg">{r.label}</span>
                          <span className="shrink-0 text-[11px] text-faint">{relTime(r.created_at)}</span>
                        </div>
                        <div className="flex min-w-0 items-center gap-1.5 text-xs text-muted">
                          <KindBadge r={r} />
                          <span className="truncate">
                            {summaryWhat(r) === r.label ? '' : `${summaryWhat(r)} · `}
                            {monthYear(r.start)} → {monthYear(r.end)}
                          </span>
                        </div>
                        <div className="mt-1 flex flex-wrap gap-x-3 text-xs tabular-nums [&>span]:whitespace-nowrap">
                          <span className={signClass(r.total_return)}>{spct(r.total_return)}</span>
                          <span className="text-muted">
                            DD <span className="text-neg">{pct(r.max_drawdown, 1)}</span>
                          </span>
                          {r.sharpe_excess !== undefined && r.sharpe_excess !== null ? (
                            <span className="text-muted" title={`Sharpe net of the T-bill; ${num(r.sharpe)} at rf = 0`}>
                              Sharpe (net) {num(r.sharpe_excess)}
                            </span>
                          ) : (
                            <span className="text-muted" title="Sharpe at rf = 0 (run saved before the net-of-T-bill Sharpe)">
                              Sharpe (rf 0) {num(r.sharpe)}
                            </span>
                          )}
                          {(r.kind !== 'portfolio' || (r.trades ?? 0) > 0) && (
                            <span className="text-faint">{r.trades ?? 0} trades</span>
                          )}
                        </div>
                      </button>
                      <div className="flex shrink-0 items-center">
                        <PinRunButton mode={r.kind === 'portfolio' ? 'portfolio' : 'options'} runId={r.id} label={r.label} />
                      </div>
                      {(sets[r.id] || r.improve_set) && (
                        <div className="flex shrink-0 items-center">
                          <button
                            type="button"
                            onClick={() => {
                              setDrawer(false)
                              if (sets[r.id]) openImproveSet(r.id)
                              else openSetById(r.improve_set!)
                            }}
                            title={sets[r.id] ? "Open this run's improve-vs-SPY result" : 'Open the improve set this variant came from'}
                            aria-label={`Improve result for ${r.label}`}
                            className="flex h-10 items-center gap-1 rounded-md px-2 text-xs text-accent hover:bg-accent-soft"
                          >
                            <Icon name="spark" className="size-3" />
                            <span className="hidden sm:inline">Improve</span>
                          </button>
                        </div>
                      )}
                      <div className="flex shrink-0 items-center pr-2">
                        {confirm === r.id ? (
                          <button
                            type="button"
                            onClick={async () => {
                              try {
                                await deleteRun(r.id)
                                setSel(sel.filter((x) => x !== r.id))
                              } catch (e) {
                                setErr((e as Error).message)
                              }
                              setConfirm(null)
                            }}
                            onBlur={() => setConfirm(null)}
                            autoFocus
                            className="min-h-10 rounded-md bg-neg-soft px-2.5 text-xs font-medium text-neg"
                          >
                            Delete?
                          </button>
                        ) : (
                          <button
                            type="button"
                            onClick={() => setConfirm(r.id)}
                            aria-label={`Delete ${r.label}`}
                            className="flex size-10 items-center justify-center rounded-md text-faint hover:bg-neg-soft hover:text-neg"
                          >
                            <Icon name="trash" />
                          </button>
                        )}
                      </div>
                    </li>
                  )
                })}
              </ul>
            </div>
            <div className="flex shrink-0 items-center gap-2 border-t border-line p-3 pb-[max(0.75rem,env(safe-area-inset-bottom))]">
              <span className="text-xs text-muted">
                {sel.length ? `${sel.length} selected` : `Select 2–${MAX_COMPARE} runs to compare`}
              </span>
              {sel.length > 0 && (
                <button type="button" onClick={() => setSel([])} className="min-h-10 px-2 text-xs text-accent">
                  Clear
                </button>
              )}
              <Button variant="primary" className="ml-auto" disabled={sel.length < 2 || busy} onClick={startCompare}>
                {busy ? <Spinner /> : <Icon name="compare" />} Compare
              </Button>
            </div>
          </>
        )}
      </aside>
    </div>
  )
}

function KindBadge({ r }: { r: RunSummary }) {
  const pf = r.kind === 'portfolio'
  return (
    <>
      {r.origin === 'assistant' && (
        <span className="inline-flex shrink-0 items-center gap-0.5 rounded bg-raised px-1.5 py-px text-[10px] font-semibold tracking-wide text-muted uppercase" title="Saved by Improve vs SPY">
          <Icon name="spark" className="size-2.5 text-accent" />
          AI
        </span>
      )}
      <KindLabel pf={pf} />
    </>
  )
}

function KindLabel({ pf }: { pf: boolean }) {
  return (
    <span
      className={cx(
        'shrink-0 rounded px-1.5 py-px text-[10px] font-semibold tracking-wide uppercase',
        pf ? 'bg-pos-soft text-pos' : 'bg-accent-soft text-accent',
      )}
    >
      {pf ? 'Portfolio' : 'Options'}
    </span>
  )
}

/** What a listed run traded: the holdings string for portfolios (plus the overlay), else ticker · structure. */
function summaryWhat(r: RunSummary): string {
  if (r.kind !== 'portfolio') return `${r.ticker} · ${r.structure}`
  const overlay = !r.structure ? '' : r.structure === 'Covered call' || r.structure === 'Collar' ? ` + ${r.structure === 'Collar' ? 'collars' : 'covered calls'} on ${r.ticker}` : ` + ${r.ticker} ${r.structure}`
  return `${r.holdings ?? 'portfolio'}${overlay}`
}

function Compare({ runs }: { runs: AnyRun[] }) {
  const pal = usePalette()
  const phone = useIsPhone()
  const option = useMemo<ChartOption>(() => {
    const b = baseOption(pal, phone)
    return {
      ...b,
      grid: { ...b.grid, right: 20, top: phone ? 8 + 20 * Math.ceil(runs.length / 2) : 40 },
      tooltip: { ...b.tooltip, valueFormatter: (v: number) => num(v, 3) },
      legend: { ...b.legend, type: 'scroll', left: 0, right: 0 },
      xAxis: {
        type: 'time',
        ...axisStyle(pal),
        splitLine: { show: false },
        axisLabel: { color: pal.faint, hideOverlap: true, formatter: (v: number) => shortDate(new Date(v).toISOString().slice(0, 10)) },
      },
      yAxis: { type: 'value', scale: true, ...axisStyle(pal, phone), axisLabel: { color: pal.faint, formatter: (v: number) => num(v, 2) } },
      dataZoom: [{ type: 'inside' }],
      series: runs.map((r, i) => ({
        name: r.label,
        type: 'line',
        showSymbol: false,
        data: r.series.date.map((d, j) => [d, r.series.equity[j] / runCapital(r)]),
        lineStyle: { width: 1.8, color: pal.series[i % pal.series.length] },
        itemStyle: { color: pal.series[i % pal.series.length] },
      })),
    }
  }, [runs, pal, phone])
  const stats: [string, (r: AnyRun) => string, (r: AnyRun) => string][] = [
    ['Total return', (r) => spct(r.stats.total_return), (r) => signClass(r.stats.total_return)],
    ['CAGR', (r) => spct(r.stats.cagr), (r) => signClass(r.stats.cagr)],
    ['Max drawdown', (r) => pct(r.stats.max_drawdown), () => 'text-neg'],
    ['Sharpe (net of T-bill)', (r) => num(r.stats.sharpe_excess), () => ''],
    ['Sharpe (rf = 0)', (r) => num(r.stats.sharpe), () => 'text-muted'],
    ['Options P&L', (r) => smoney(r.stats.options_pnl), (r) => signClass(r.stats.options_pnl)],
    ['Sortino', (r) => num(r.stats.sortino), () => ''],
    ['Volatility', (r) => pct(r.stats.volatility, 1), () => ''],
    ['Benchmark', (r) => `${benchName(r)} ${spct(r.stats.bench_total_return)}`, () => 'text-muted'],
    ['Win rate', (r) => pct(r.stats.win_rate, 0), () => ''],
    ['Profit factor', (r) => num(r.stats.profit_factor), () => ''],
    ['Trades', (r) => String(r.stats.trades ?? 0), () => ''],
    ['Max BP used', (r) => pct(r.stats.max_bp_util, 0), () => ''],
    ['Max leverage', (r) => (isPf(r) ? `${num(r.stats.max_gross_leverage)}×` : '—'), () => ''],
    ['Range', (r) => `${monthYear(runStartEnd(r)[0])} → ${monthYear(runStartEnd(r)[1])}`, () => 'text-muted'],
  ]
  return (
    <div className="min-h-0 flex-1 overflow-y-auto p-3 sm:p-4">
      <div className="mb-1 text-xs font-medium text-muted">Growth of 1</div>
      <EChart option={option} height={phone ? 260 : 320} />
      <div className="mt-4 overflow-x-auto rounded-lg border border-line">
        <table className="w-full text-sm tabular-nums">
          <thead>
            <tr className="border-b border-line">
              <th className="sticky left-0 bg-panel px-3 py-2 text-left text-xs font-medium text-faint" />
              {runs.map((r, i) => (
                <th key={r.id} className="min-w-[8rem] px-3 py-2 text-right text-xs font-medium text-fg">
                  <span className="mr-1.5 inline-block size-2 rounded-full" style={{ background: pal.series[i % pal.series.length] }} />
                  {r.label}
                  <div className="font-normal text-faint">
                    <span className={isPf(r) ? 'text-pos' : 'text-accent'}>{isPf(r) ? 'Portfolio' : 'Options'}</span> · {runWhat(r)}
                  </div>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {stats.map(([label, f, cls]) => (
              <tr key={label} className="border-b border-line last:border-0">
                <td className="sticky left-0 bg-panel px-3 py-2 text-xs whitespace-nowrap text-muted">{label}</td>
                {runs.map((r) => (
                  <td key={r.id} className={cx('px-3 py-2 text-right whitespace-nowrap', cls(r))}>
                    {f(r)}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}
