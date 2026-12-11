import { useMemo } from 'react'
import { useStore, type PfTab } from '../../store'
import { kmoney, money, monthYear, num, pct, relTime, signClass, smoney, spct } from '../../lib/format'
import { diffPf, holdingsString, pfRequest } from '../../lib/portfolio'
import type { CcHolding, PfRun } from '../../types'
import { useElapsed } from '../RunButton'
import { EquityTab } from '../results/EquityTab'
import { RulesAndEvents } from '../results/OtherTabs'
import { TradesTab } from '../results/TradesTab'
import { Banner, Card, cx, Skeleton, Tile } from '../ui'
import { DataWarnings } from '../results/DataWarnings'
import { ImproveButton } from '../../assistant/ImproveButton'
import { TearSheetButton } from '../results/TearSheetButton'
import { AllocationTab, AttributionTab, FinancingTab, PfExportTab, PfSweepTab, RebalancesTab } from './PfTabs'
import { JournalTab } from '../journal/JournalTab' // audit journal tab
import { AnatomyTab } from '../anatomy/AnatomyTab' // anatomy tab
import { ExposureTab } from '../exposure/ExposureTab' // exposure tab
import { IntradayTab } from '../intraday/IntradayTab' // intraday tab
import { hasXs, MoneyMarketTiles } from '../results/Results'
import { PinButton } from '../tweak/PinButton' // tweak loop
import { ResultDeltas } from '../tweak/ResultDeltas' // tweak loop

export function PfResults() {
  const run = useStore((s) => s.pfRun)
  const running = useStore((s) => s.pfRunning)
  const err = useStore((s) => s.pfRunError)
  if (running) return <PfRunningState />
  if (!run)
    return (
      <>
        {err && <Banner tone="error">{err}</Banner>}
        <PfEmptyState />
      </>
    )
  return (
    <div className="flex flex-col gap-4">
      {err && <Banner tone="error">{err}</Banner>}
      <PfHeader run={run} />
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
      <ResultDeltas mode="portfolio" run={run} />
      <PfKpis run={run} />
      <PfResultTabs run={run} />
    </div>
  )
}

function PfEmptyState() {
  const presetName = useStore((s) => s.pfPresetName)
  return (
    <Card className="flex flex-col items-center gap-2 px-6 py-12 text-center">
      <svg viewBox="0 0 64 40" className="h-10 w-16 text-faint" aria-hidden="true">
        <rect x="4" y="22" width="10" height="14" rx="2" fill="currentColor" opacity=".5" />
        <rect x="20" y="14" width="10" height="22" rx="2" fill="currentColor" opacity=".65" />
        <rect x="36" y="18" width="10" height="18" rx="2" fill="currentColor" opacity=".5" />
        <rect x="52" y="6" width="10" height="30" rx="2" fill="currentColor" opacity=".8" />
      </svg>
      <div className="text-sm font-semibold text-fg">No portfolio backtest yet</div>
      <p className="max-w-sm text-sm text-muted">
        Pick holdings on the left. The snapshot shows what the account would hold today; run it to see how it did over
        the whole range, with or without an options overlay.
      </p>
      {presetName && <p className="text-xs text-faint">Preset: {presetName}</p>}
    </Card>
  )
}

function PfRunningState() {
  const since = useStore((s) => s.pfRunSince)
  const pf = useStore((s) => s.pf)
  const on = useStore((s) => s.overlayOn)
  const secs = useElapsed(since, true)
  const phase =
    secs < 2 ? 'Loading prices for every holding…' : secs < 5 ? (on ? 'Trading the overlay in the shared account…' : 'Rebalancing and accruing interest…') : 'Computing stats and attribution…'
  return (
    <div className="flex flex-col gap-4" aria-busy="true">
      <Card className="px-4 py-3.5">
        <div className="flex items-center justify-between gap-3">
          <div className="min-w-0">
            <div className="truncate text-sm font-semibold text-fg">Backtesting {pf ? holdingsString(pf, 3) : ''}{on ? ' + overlay' : ''}</div>
            <div className="text-xs text-muted">{phase}</div>
          </div>
          <div className="text-sm text-muted tabular-nums">{secs.toFixed(1)}s</div>
        </div>
        <div className="indeterminate mt-3 h-1 rounded-full bg-raised text-accent" />
        <div className="mt-2 text-xs text-faint">The first run on a fresh connection can take ~20 s per new symbol.</div>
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

function PfHeader({ run }: { run: PfRun }) {
  const pf = useStore((s) => s.pf)
  const overlay = useStore((s) => s.overlay)
  const on = useStore((s) => s.overlayOn)
  const runPortfolio = useStore((s) => s.runPortfolio)
  const changed = useMemo(() => (pf ? diffPf(run.config, pfRequest(pf, overlay, on)) : []), [run, pf, overlay, on])
  const p = run.config.portfolio
  const o = run.config.options
  return (
    <div className="flex flex-wrap items-start justify-between gap-2">
      <div className="min-w-0">
        <h2 className="truncate text-base font-semibold text-fg">{run.label}</h2>
        <div className="text-xs text-muted">
          {holdingsString(p, 6)}
          {o ? ` + ${coveredLabel(run) ?? `${o.ticker} ${o.structure}`}` : ''} · {monthYear(p.start)} → {monthYear(p.end)} · {num(p.leverage)}× ·{' '}
          {p.rebalance} rebalance · ran in {num(run.seconds, 1)}s · snapshot {run.lake_snapshot} · {relTime(run.created_at)}
        </div>
      </div>
      <div className="flex max-w-full flex-wrap items-center gap-2">
      {changed.length > 0 && (
        <button
          type="button"
          onClick={() => runPortfolio()}
          title={`Changed: ${changed.join(', ')}`}
          className="fade-in inline-flex min-h-9 max-w-full items-center gap-1.5 rounded-full border border-warn/40 bg-warn/10 px-3 text-xs text-fg hover:bg-warn/20"
        >
          <span className="size-1.5 shrink-0 rounded-full bg-warn" />
          <span className="truncate">
            Settings changed
            <span className="text-muted">
              {' '}
              ({changed.slice(0, 3).join(', ')}
              {changed.length > 3 ? ` +${changed.length - 3}` : ''})
            </span>
            : run again
          </span>
        </button>
      )}
      <PinButton mode="portfolio" runId={run.id} />
      <TearSheetButton runId={run.id} />
      <ImproveButton runId={run.id} kind="portfolio" label={run.label} />
      </div>
    </div>
  )
}

function PfKpis({ run }: { run: PfRun }) {
  const s = run.stats
  const b = run.config.portfolio.benchmark
  const tone = (x: number | null | undefined) => (signClass(x) === 'text-pos' ? 'pos' : signClass(x) === 'text-neg' ? 'neg' : '')
  const vs = (a: number | null | undefined, v: number | null | undefined, fmt: (x: number) => string) => {
    if (v === null || v === undefined) return null
    const better = a !== null && a !== undefined && a > v
    return (
      <span>
        {b} {fmt(v)}{' '}
        <span className={better ? 'text-pos' : 'text-faint'} aria-label={better ? 'beats benchmark' : 'trails benchmark'}>
          {better ? '▲' : '▼'}
        </span>
      </span>
    )
  }
  const net = (s.interest_earned ?? 0) - (s.interest_paid ?? 0)
  const hasNet = s.interest_earned !== undefined || s.interest_paid !== undefined
  const mc = s.margin_calls ?? 0
  const hasOverlay = !!run.config.options
  return (
    <div className="flex flex-col gap-2">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <Tile label="Final equity" value={money(s.final_equity)} sub={`from ${kmoney(run.config.portfolio.capital)}`} />
        <Tile label="Total return" value={spct(s.total_return)} tone={tone(s.total_return)} sub={vs(s.total_return, s.bench_total_return, (x) => spct(x))} />
        <Tile label="CAGR" value={spct(s.cagr)} tone={tone(s.cagr)} sub={vs(s.cagr, s.bench_cagr, (x) => spct(x))} />
        <Tile label="Max drawdown" value={pct(s.max_drawdown)} tone="neg" sub={vs(s.max_drawdown, s.bench_max_drawdown, (x) => pct(x))} />
      </div>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-5">
        <Tile
          label={hasXs(s) ? 'Sharpe (net) · Sortino' : 'Sharpe (rf 0) · Sortino'}
          wrapSub
        title={hasXs(s) ? `Sharpe net of the T-bill (rf ${pct(s.rf)}); rf 0: ${num(s.sharpe)}` : 'Sharpe at rf = 0 (older run)'}
          value={`${num(hasXs(s) ? s.sharpe_excess : s.sharpe)} · ${num(s.sortino)}`}
          sub={`${hasXs(s) ? `rf 0: ${num(s.sharpe)} · ` : ''}${
            s.bench_sharpe !== undefined && s.bench_sharpe !== null
              ? `${b} ${num(hasXs(s) ? s.bench_sharpe_excess : s.bench_sharpe)} · ${num(s.bench_sortino)}`
              : ''
          }`}
        />
        <Tile
          label="Options P&L"
          value={hasOverlay ? smoney(s.options_pnl) : '—'}
          tone={hasOverlay ? tone(s.options_pnl) : ''}
          sub={hasOverlay ? `${s.trades ?? 0} trades · ${pct(s.win_rate, 0)} won` : 'no overlay'}
        />
        <Tile label="Max leverage" value={`${num(s.max_gross_leverage)}×`} sub={`gross · avg ${num(s.avg_gross_leverage)}×`} />
        <Tile label="Max loan" value={money(s.max_loan)} tone={(s.max_loan ?? 0) > 0 ? 'neg' : ''} sub={<span className={mc ? 'text-neg' : ''}>{mc} margin call{mc === 1 ? '' : 's'}</span>} />
        <Tile
          className="col-span-2 sm:col-span-1"
          label="Net interest"
          value={hasNet ? smoney(net) : '—'}
          tone={tone(net)}
          sub={`earned ${kmoney(s.interest_earned)} · paid ${kmoney(s.interest_paid)}`}
        />
      </div>
      <MoneyMarketTiles s={s} />
      {s.cc_contracts_sold !== undefined && s.cc_contracts_sold !== null && (
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
          <Tile
            label="Calls sold"
            value={num(s.cc_contracts_sold, 0)}
            sub={`${s.trades ?? 0} trades · ${s.cc_take_profits ?? 0} take profits · premium ${kmoney(s.premium)}`}
          />
          <Tile
            label="Called away"
            value={`${s.cc_called_away ?? 0}×`}
            sub={`${num(s.cc_shares_called_away, 0)} shares at the strike`}
          />
          {(s.cc_underlyings ?? 1) > 1 ? (
            <Tile
              label="Holdings covered"
              value={`${(run.cc_holdings ?? []).filter((h) => h.symbol !== 'TOTAL' && h.contracts_sold > 0).length} of ${s.cc_underlyings}`}
              sub="sold calls · see the table below"
            />
          ) : (
            <Tile
              label="Shares at end"
              value={num(s.shares_end, 2)}
              sub={`basis ${num(s.cost_basis_end)} · net ${num(s.net_basis_end)}`}
            />
          )}
          <Tile
            label="Basis guard · flags"
            value={`${s.cc_strikes_raised ?? 0} raised · ${s.cc_skipped_below_basis ?? 0} skipped`}
            sub={`${s.cc_early_assignment_risk ?? 0} early-assignment risk · ${s.cc_uncovered_days ?? 0} uncovered days`}
          />
        </div>
      )}
      {s.put_assignments !== undefined && s.put_assignments !== null && (
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
          <Tile
            label="Puts assigned"
            value={`${s.put_assignments}×`}
            sub={`${num(s.put_shares_assigned, 0)} shares · ${kmoney(s.put_cash_assigned)} paid at the strike`}
          />
          <Tile label="Put underlyings" value={num(s.put_underlyings, 0)} sub={`${s.trades ?? 0} trades · premium ${kmoney(s.premium)}`} />
        </div>
      )}
      {run.cc_holdings && run.cc_holdings.length > 0 && (
        <CcHoldingsTable rows={run.cc_holdings} lots={!!run.config.options?.cc_round_lots} />
      )}
      {s.fund_expenses !== undefined && s.fund_expenses !== null && (
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
          <Tile
            label="Fund expenses"
            value={money(s.fund_expenses)}
            sub={`avg ${pct(s.avg_expense_ratio, 2)}/yr · already in the prices`}
          />
        </div>
      )}
    </div>
  )
}

function PfResultTabs({ run }: { run: PfRun }) {
  const tab = useStore((s) => s.pfTab)
  const setTab = useStore((s) => s.setPfTab)
  const hasOverlay = !!run.config.options || run.trades.length > 0
  const tabs: { id: PfTab; label: string; n?: number }[] = [
    { id: 'equity', label: 'Equity' },
    { id: 'allocation', label: 'Allocation' },
    { id: 'attribution', label: 'Attribution' },
    { id: 'financing', label: 'Financing & margin' },
    { id: 'rebalances', label: 'Rebalances', n: run.rebalances.length },
    ...(hasOverlay ? [{ id: 'trades' as const, label: 'Options trades', n: run.trades.length }] : []),
    { id: 'rules', label: 'Rules & events' },
    { id: 'sweep', label: 'Sweep' },
    { id: 'journal', label: 'Journal' }, // audit journal tab
    { id: 'anatomy', label: 'Anatomy' }, // anatomy tab
    { id: 'exposure', label: 'Exposure' }, // exposure tab
    ...(hasOverlay ? [{ id: 'intraday' as const, label: 'Intraday' }] : []), // intraday tab
    { id: 'export', label: 'Export' },
  ]
  const active = tabs.some((t) => t.id === tab) ? tab : 'equity'
  return (
    <div>
      <div role="tablist" aria-label="Results" className="-mx-3 flex gap-1 overflow-x-auto border-b border-line px-3 no-scrollbar sm:mx-0 sm:px-0">
        {tabs.map((t) => (
          <button
            key={t.id}
            type="button"
            role="tab"
            aria-selected={active === t.id}
            onClick={() => setTab(t.id)}
            className={cx(
              'relative min-h-11 shrink-0 px-3 text-sm whitespace-nowrap transition-colors',
              active === t.id ? 'font-medium text-fg' : 'text-muted hover:text-fg',
            )}
          >
            {t.label}
            {t.n !== undefined && <span className="ml-1 text-xs text-faint tabular-nums">{t.n}</span>}
            {active === t.id && <span className="absolute right-2 bottom-0 left-2 h-0.5 rounded-full bg-accent" />}
          </button>
        ))}
      </div>
      <div className="fade-in pt-4" key={active} role="tabpanel">
        {active === 'equity' && <EquityTab run={run} />}
        {active === 'allocation' && <AllocationTab run={run} />}
        {active === 'attribution' && <AttributionTab run={run} />}
        {active === 'financing' && <FinancingTab run={run} />}
        {active === 'rebalances' && <RebalancesTab run={run} />}
        {active === 'trades' && <TradesTab run={run} />}
        {active === 'rules' && <RulesAndEvents run={run} />}
        {active === 'sweep' && <PfSweepTab run={run} />}
        {active === 'export' && <PfExportTab run={run} />}
        {active === 'journal' && <JournalTab run={run} />}{/* audit journal tab */}
        {active === 'anatomy' && <AnatomyTab run={run} />}{/* anatomy tab */}
        {active === 'exposure' && <ExposureTab run={run} />}{/* exposure tab */}
        {active === 'intraday' && <IntradayTab run={run} />}{/* intraday tab */}
      </div>
    </div>
  )
}

/** 'covered calls on all holdings' / '… on AAPL, MSFT' for a covered-call run, else null. */
function coveredLabel(run: PfRun): string | null {
  const o = run.config.options
  if (!o || !run.cc_holdings?.length) return null
  const u = o.cc_underlyings ?? 'all'
  return `covered calls on ${u === 'all' ? 'all holdings' : u.join(', ')}`
}

/** Covered calls per holding; the TOTAL row sums the additive columns (shares and basis are per holding). */
function CcHoldingsTable({ rows, lots }: { rows: CcHolding[]; lots: boolean }) {
  const cols: { label: string; title?: string; f: (r: CcHolding) => React.ReactNode; cls?: (r: CcHolding) => string }[] = [
    { label: 'Calls sold', f: (r) => num(r.contracts_sold, 0) },
    { label: 'Premium', f: (r) => money(r.premium) },
    { label: 'Options P&L', title: 'closed trades net of fees, plus open calls marked at the last close', f: (r) => smoney(r.options_pnl), cls: (r) => signClass(r.options_pnl) },
    { label: 'Take profits', f: (r) => r.take_profits },
    { label: 'Expired worthless', f: (r) => r.expired_worthless },
    { label: 'Called away', f: (r) => `${r.called_away}× · ${num(r.shares_called_away, 0)} sh` },
    { label: 'Dividends', f: (r) => money(r.dividends) },
    { label: 'Shares at end', f: (r) => (r.shares_end === null ? '' : num(r.shares_end, 2)) },
    { label: 'Cost basis', f: (r) => (r.cost_basis_end === null ? '' : num(r.cost_basis_end)) },
    { label: 'Open', title: 'call contracts still open at the end', f: (r) => r.open_contracts },
    { label: 'Uncovered days', title: 'days with calls left uncovered by a share sale (naked-call margin)', f: (r) => r.uncovered_days ?? '' },
    { label: 'Re-entries', title: 'calls sold the day shares were bought back after a call-away', f: (r) => r.reentries ?? 0 },
    { label: 'Rebuys', title: 'buy-backs after call-aways: full / partial (free cash ran short)', f: (r) => `${r.rebuys_full ?? 0} / ${r.rebuys_partial ?? 0}` },
    { label: 'Rebuy pending', title: 'called-away shares not yet bought back at the end', f: (r) => num(r.rebuy_pending_shares ?? 0, 1) },
    ...(lots
      ? [
          { label: 'Lot top-ups', title: 'round-lot purchases from free cash', f: (r: CcHolding) => r.lot_topups ?? 0 },
          { label: 'Shares bought', title: 'shares bought to complete round lots', f: (r: CcHolding) => num(r.shares_bought_for_lots ?? 0, 2) },
          { label: 'Cash used', title: 'cash spent on round lots, incl. trading cost', f: (r: CcHolding) => money(r.cash_used_for_lots ?? 0) },
          { label: 'Lots held', title: 'rebalances that kept shares under open calls', f: (r: CcHolding) => r.rebalances_held ?? 0 },
        ]
      : []),
  ]
  return (
    <Card className="overflow-hidden">
      <div className="border-b border-line px-4 py-2.5">
        <h3 className="text-sm font-semibold text-fg">Covered calls by holding</h3>
        <p className="text-xs text-faint">Each holding’s own calls, call-aways and dividends; the total is their sum</p>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-sm tabular-nums" aria-label="Covered calls by holding">
          <thead>
            <tr className="border-b border-line text-xs text-faint">
              <th scope="col" className="sticky left-0 bg-panel px-4 py-1.5 text-left font-medium">Holding</th>
              {cols.map((c) => (
                <th key={c.label} scope="col" title={c.title} className="px-2 py-1.5 text-right font-medium whitespace-nowrap">
                  {c.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => {
              const tot = r.symbol === 'TOTAL'
              return (
                <tr key={r.symbol} className={cx('border-b border-line last:border-b-0', tot && 'border-t border-line-strong font-semibold')}>
                  <th scope="row" className={cx('sticky left-0 bg-panel px-4 py-1.5 text-left font-semibold text-fg', r.never_traded ? 'min-w-[10.5rem]' : 'whitespace-nowrap')}>
                    {tot ? 'Total' : r.symbol}
                    {r.never_traded && <div className="text-xs leading-snug font-normal text-warn">no calls: {r.never_traded}</div>}
                  </th>
                  {cols.map((c) => (
                    <td key={c.label} className={cx('px-2 py-1.5 text-right whitespace-nowrap text-fg', c.cls?.(r))}>
                      {c.f(r)}
                    </td>
                  ))}
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </Card>
  )
}
