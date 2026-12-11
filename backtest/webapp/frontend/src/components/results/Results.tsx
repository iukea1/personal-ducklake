import { useMemo } from 'react'
import { useStore, type ResultTab } from '../../store'
import { diffConfig, fieldLabel } from '../../lib/fields'
import { kmoney, money, monthYear, num, pct, relTime, signClass, smoney, spct } from '../../lib/format'
import type { Run, Stats } from '../../types'
import { useElapsed } from '../RunButton'
import { Banner, Card, cx, Skeleton, Tile } from '../ui'
import { DataWarnings } from './DataWarnings'
import { EquityTab } from './EquityTab'
import { TradesTab } from './TradesTab'
import { RiskTab } from './RiskTab'
import { DataTab, ExitsTab, ExportTab } from './OtherTabs'
import { SweepTab } from './SweepTab'
import { RegimesTab } from './RegimesTab'
import { ImproveButton } from '../../assistant/ImproveButton'
import { TearSheetButton } from './TearSheetButton'
import { PinButton } from '../tweak/PinButton' // tweak loop
import { ResultDeltas } from '../tweak/ResultDeltas' // tweak loop
import { JournalTab } from '../journal/JournalTab' // audit journal tab
import { AnatomyTab } from '../anatomy/AnatomyTab' // anatomy tab
import { ExposureTab } from '../exposure/ExposureTab' // exposure tab
import { IntradayTab } from '../intraday/IntradayTab' // intraday tab

export function marginCalls(run: Run): number {
  const fromSummary = run.event_summary
    .filter((e) => /margin call/i.test(e.type))
    .reduce((a, e) => a + e.count, 0)
  if (fromSummary) return fromSummary
  return run.events.filter((e) => /margin call/i.test(e.type)).length
}

export function Results() {
  const run = useStore((s) => s.run)
  const running = useStore((s) => s.running)
  const runError = useStore((s) => s.runError)

  if (running) return <RunningState />
  if (!run)
    return (
      <>
        {runError && <Banner tone="error">{runError}</Banner>}
        <EmptyState />
      </>
    )
  return (
    <div className="flex flex-col gap-4">
      {runError && <Banner tone="error">{runError}</Banner>}
      <ResultHeader run={run} />
      {run.warnings && run.warnings.length > 0 && (
        <Banner>
          {run.warnings.length === 1 ? (
            run.warnings[0]
          ) : (
            <ul className="list-disc pl-4">
              {run.warnings.map((w) => (
                <li key={w}>{w}</li>
              ))}
            </ul>
          )}
        </Banner>
      )}
      <DataWarnings items={run.data_warnings} />
      <ResultDeltas mode="options" run={run} />
      <Kpis run={run} />
      <ResultTabs run={run} />
    </div>
  )
}

function EmptyState() {
  const presetName = useStore((s) => s.presetName)
  return (
    <Card className="flex flex-col items-center gap-2 px-6 py-12 text-center">
      <svg viewBox="0 0 64 40" className="h-10 w-16 text-faint" aria-hidden="true">
        <path d="M2 34 L18 26 L28 30 L42 12 L52 18 L62 6" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
      <div className="text-sm font-semibold text-fg">No backtest yet</div>
      <p className="max-w-sm text-sm text-muted">
        Build a trade on the left. The preview shows exactly what it would open; run it to see how the rules did
        over the whole range.
      </p>
      {presetName && <p className="text-xs text-faint">Preset: {presetName}</p>}
    </Card>
  )
}

function RunningState() {
  const since = useStore((s) => s.runSince)
  const config = useStore((s) => s.config)
  const secs = useElapsed(since, true)
  const phase =
    secs < 2 ? 'Picking contracts for each entry…' : secs < 6 ? 'Marking positions every session…' : 'Computing stats and margin…'
  return (
    <div className="flex flex-col gap-4" aria-busy="true">
      <Card className="px-4 py-3.5">
        <div className="flex items-center justify-between gap-3">
          <div className="min-w-0">
            <div className="text-sm font-semibold text-fg">
              Backtesting {config?.ticker} {config?.structure}
            </div>
            <div className="text-xs text-muted">{phase}</div>
          </div>
          <div className="text-sm text-muted tabular-nums">{secs.toFixed(1)}s</div>
        </div>
        <div className="indeterminate mt-3 h-1 rounded-full bg-raised text-accent" />
        <div className="mt-2 text-xs text-faint">The first run on a fresh connection can take ~20 s.</div>
      </Card>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {Array.from({ length: 8 }, (_, i) => (
          <Skeleton key={i} className="h-[74px]" />
        ))}
      </div>
      <Skeleton className="h-[360px]" />
    </div>
  )
}

function ResultHeader({ run }: { run: Run }) {
  const config = useStore((s) => s.config)
  const runBacktest = useStore((s) => s.runBacktest)
  const changed = useMemo(() => (config ? diffConfig(run.config, config) : []), [run, config])
  const c = run.config
  return (
    <div className="flex flex-wrap items-start justify-between gap-2">
      <div className="min-w-0">
        <h2 className="truncate text-base font-semibold text-fg">{run.label}</h2>
        <div className="text-xs text-muted">
          {c.ticker} · {c.structure} · {monthYear(c.start)} → {monthYear(c.end)} · {run.trades.length} trades · ran
          in {num(run.seconds, 1)}s · snapshot {run.lake_snapshot} · {relTime(run.created_at)}
        </div>
      </div>
      <div className="flex max-w-full flex-wrap items-center gap-2">
      {changed.length > 0 && (
        <button
          type="button"
          onClick={() => runBacktest()}
          title={`Changed: ${changed.map(fieldLabel).join(', ')}`}
          className="fade-in inline-flex min-h-9 max-w-full items-center gap-1.5 rounded-full border border-warn/40 bg-warn/10 px-3 text-xs text-fg hover:bg-warn/20"
        >
          <span className="size-1.5 shrink-0 rounded-full bg-warn" />
          <span className="truncate">
            Settings changed
            <span className="text-muted">
              {' '}
              ({changed.slice(0, 3).map(fieldLabel).join(', ')}
              {changed.length > 3 ? ` +${changed.length - 3}` : ''})
            </span>
            : run again
          </span>
        </button>
      )}
      <PinButton mode="options" runId={run.id} />
      <TearSheetButton runId={run.id} />
      <ImproveButton runId={run.id} kind="options" label={run.label} />
      </div>
    </div>
  )
}

/** the run carries the Sharpe net of the T-bill (runs saved before 2026-12-05 have only the rf = 0 one) */
export function hasXs(s: Stats): boolean {
  return s.sharpe_excess !== undefined && s.sharpe_excess !== null
}

function Kpis({ run }: { run: Run }) {
  const s = run.stats
  const t = run.config.ticker
  const tone = (x: number | null | undefined) => (signClass(x) === 'text-pos' ? 'pos' : signClass(x) === 'text-neg' ? 'neg' : '')
  const vs = (a: number | null | undefined, b: number | null | undefined, fmt: (x: number) => string) => {
    if (b === null || b === undefined) return null
    const better = a !== null && a !== undefined && a > b
    return (
      <span>
        {t} {fmt(b)}{' '}
        <span className={better ? 'text-pos' : 'text-faint'} aria-label={better ? 'beats benchmark' : 'trails benchmark'}>
          {better ? '▲' : '▼'}
        </span>
      </span>
    )
  }
  const mc = marginCalls(run)
  return (
    <div className="flex flex-col gap-2">
    <div className="grid grid-cols-2 gap-2 sm:grid-cols-12">
      <Tile className="sm:col-span-3" label="Final equity" value={money(s.final_equity)} sub={`from ${kmoney(run.config.capital)}`} />
      <Tile className="sm:col-span-3"
        label="Total return"
        value={spct(s.total_return)}
        tone={tone(s.total_return)}
        sub={vs(s.total_return, s.bench_total_return, (x) => spct(x))}
      />
      <Tile className="sm:col-span-3" label="CAGR" value={spct(s.cagr)} tone={tone(s.cagr)} sub={vs(s.cagr, s.bench_cagr, (x) => spct(x))} />
      <Tile className="sm:col-span-3"
        label="Max drawdown"
        value={pct(s.max_drawdown)}
        tone="neg"
        sub={vs(s.max_drawdown, s.bench_max_drawdown, (x) => pct(x))}
      />
      <Tile className="sm:col-span-4"
        label={hasXs(s) ? 'Sharpe (net) · Sortino' : 'Sharpe (rf 0) · Sortino'}
        wrapSub
        title={hasXs(s) ? `Sharpe net of the T-bill (rf ${pct(s.rf)}); rf 0: ${num(s.sharpe)}` : 'Sharpe at rf = 0 (older run)'}
        value={`${num(hasXs(s) ? s.sharpe_excess : s.sharpe)} · ${num(s.sortino)}`}
        sub={
          <span>
            {hasXs(s) && <>rf 0: {num(s.sharpe)} · </>}
            {s.bench_sharpe !== undefined && s.bench_sharpe !== null && (
              <>
                {t} {num(hasXs(s) ? s.bench_sharpe_excess : s.bench_sharpe)} · {num(s.bench_sortino)}
              </>
            )}
          </span>
        }
      />
      <Tile className="sm:col-span-4"
        label="Win rate · PF"
        value={`${pct(s.win_rate, 0)} · ${num(s.profit_factor)}`}
        sub={
          s.options_pnl !== undefined && s.options_pnl !== null
            ? `${s.trades ?? 0} trades · opt. P&L ${smoney(s.options_pnl)}`
            : `${s.trades ?? 0} trades · exp. ${money(s.expectancy)}`
        }
      />
      <Tile className="col-span-2 sm:col-span-4"
        label="BP used avg · max"
        value={`${pct(s.avg_bp_util, 0)} · ${pct(s.max_bp_util, 0)}`}
        sub={<span className={mc ? 'text-neg' : ''}>{mc} margin call{mc === 1 ? '' : 's'}</span>}
      />
    </div>
      <MoneyMarketTiles s={s} />
    </div>
  )
}

export function MoneyMarketTiles({ s, className }: { s: Stats; className?: string }) {
  if (s.money_market === undefined || s.money_market === null) return null
  const pool = s.pool_contracts !== undefined && s.pool_contracts !== null
  const divs = s.money_market_dividends_in ?? 0
  return (
    <div className={cx('grid grid-cols-2 gap-2', pool ? 'sm:grid-cols-4' : 'sm:grid-cols-3', className)}>
      <Tile
        label="Money market"
        value={money(s.money_market)}
        tone={(s.money_market ?? 0) > 0 ? 'pos' : ''}
        sub={`${kmoney(s.money_market_premium_in)} premium${divs ? ` · ${kmoney(divs)} dividends` : ''} · ${kmoney(s.money_market_interest)} interest`}
      />
      <Tile
        label="Drawn by losses"
        value={money(s.money_market_losses)}
        tone={(s.money_market_losses ?? 0) > 0 ? 'neg' : ''}
        sub={(s.capital_shortfall ?? 0) > 0 ? `capital still ${kmoney(s.capital_shortfall)} short` : 'capital intact'}
      />
      <Tile label="Trading equity" value={money(s.trading_equity)} sub="equity − money market (what sizing uses)" />
      {pool && (
        <Tile
          label="Pool contracts"
          value={String(s.pool_contracts ?? 0)}
          sub={`added on ${s.pool_entries ?? 0} entr${s.pool_entries === 1 ? 'y' : 'ies'}`}
        />
      )}
    </div>
  )
}

const TABS: { id: ResultTab; label: string }[] = [
  { id: 'equity', label: 'Equity' },
  { id: 'trades', label: 'Trades' },
  { id: 'risk', label: 'Risk' },
  { id: 'exits', label: 'Exit reasons' },
  { id: 'regimes', label: 'Regimes' },
  { id: 'data', label: 'Data & guard rails' },
  { id: 'sweep', label: 'Sweep' },
  { id: 'journal', label: 'Journal' }, // audit journal tab
  { id: 'anatomy', label: 'Anatomy' }, // anatomy tab
  { id: 'exposure', label: 'Exposure' }, // exposure tab
  { id: 'intraday', label: 'Intraday' }, // intraday tab
  { id: 'export', label: 'Export' },
]

function ResultTabs({ run }: { run: Run }) {
  const tab = useStore((s) => s.tab)
  const setTab = useStore((s) => s.setTab)
  return (
    <div>
      <div
        role="tablist"
        aria-label="Results"
        className="-mx-3 flex gap-1 overflow-x-auto border-b border-line px-3 no-scrollbar sm:mx-0 sm:px-0"
      >
        {TABS.map((t) => (
          <button
            key={t.id}
            type="button"
            role="tab"
            aria-selected={tab === t.id}
            onClick={() => setTab(t.id)}
            className={cx(
              'relative min-h-11 shrink-0 px-3 text-sm whitespace-nowrap transition-colors',
              tab === t.id ? 'font-medium text-fg' : 'text-muted hover:text-fg',
            )}
          >
            {t.label}
            {t.id === 'trades' && <span className="ml-1 text-xs text-faint tabular-nums">{run.trades.length}</span>}
            {tab === t.id && <span className="absolute right-2 bottom-0 left-2 h-0.5 rounded-full bg-accent" />}
          </button>
        ))}
      </div>
      <div className="fade-in pt-4" key={tab} role="tabpanel">
        {tab === 'equity' && <EquityTab run={run} />}
        {tab === 'trades' && <TradesTab run={run} />}
        {tab === 'risk' && <RiskTab run={run} />}
        {tab === 'exits' && <ExitsTab run={run} />}
        {tab === 'regimes' && <RegimesTab run={run} />}
        {tab === 'data' && <DataTab run={run} />}
        {tab === 'sweep' && <SweepTab run={run} />}
        {tab === 'export' && <ExportTab run={run} />}
        {tab === 'journal' && <JournalTab run={run} />}{/* audit journal tab */}
        {tab === 'anatomy' && <AnatomyTab run={run} />}{/* anatomy tab */}
        {tab === 'exposure' && <ExposureTab run={run} />}{/* exposure tab */}
        {tab === 'intraday' && <IntradayTab run={run} />}{/* intraday tab */}
      </div>
    </div>
  )
}

