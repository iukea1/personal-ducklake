import { Fragment, useMemo, useState } from 'react'
import { int, money, num, pct, shortDate, signClass, smoney } from '../../lib/format'
import type { BaseRun, Trade } from '../../types'
import { axisStyle, baseOption, EChart, useIsPhone, usePalette, type ChartOption } from '../EChart'
import { Card, Chip, cx, Icon, Segmented } from '../ui'
import { TradeJournalLink } from '../journal/TradeJournalLink' // audit journal link
import { TradeIntraday } from '../intraday/TradeIntraday' // intraday tab: trade drawer path

type SortKey = keyof Trade
type Col = { k: SortKey; label: string; fmt: (t: Trade) => React.ReactNode; right?: boolean; cls?: (t: Trade) => string }

const BASE_COLS: Col[] = [
  { k: 'id', label: '#', fmt: (t) => t.id, right: true },
  { k: 'entry_date', label: 'Entry', fmt: (t) => shortDate(t.entry_date) },
  { k: 'exit_date', label: 'Exit', fmt: (t) => shortDate(t.exit_date) },
  {
    k: 'legs',
    label: 'Legs',
    fmt: (t) => (
      <span className="font-mono text-xs">
        {t.legs}
        {t.entry_reason === 're-entry' && <ReentryMark />}
      </span>
    ),
  },
  { k: 'qty', label: 'Qty', fmt: (t) => t.qty, right: true },
  { k: 'dte', label: 'DTE', fmt: (t) => t.dte, right: true },
  { k: 'entry_premium', label: 'Premium', fmt: (t) => num(t.entry_premium), right: true },
  { k: 'exit_cost', label: 'Exit', fmt: (t) => num(t.exit_cost), right: true },
  { k: 'pnl', label: 'P&L', fmt: (t) => smoney(t.pnl), right: true, cls: (t) => cx('font-semibold', signClass(t.pnl)) },
  {
    k: 'pnl_pct_premium',
    label: '% prem',
    fmt: (t) => pct(t.pnl_pct_premium, 0),
    right: true,
    cls: (t) => signClass(t.pnl_pct_premium),
  },
  { k: 'return_on_margin', label: 'RoM', fmt: (t) => pct(t.return_on_margin, 1), right: true, cls: (t) => signClass(t.return_on_margin) },
  { k: 'days_held', label: 'Days', fmt: (t) => t.days_held, right: true },
  { k: 'exit_reason', label: 'Exit reason', fmt: (t) => t.exit_reason },
]

const DETAIL: [keyof Trade, string, (t: Trade) => string][] = [
  ['contracts', 'Contracts', (t) => t.contracts],
  ['expiration', 'Expiration', (t) => shortDate(t.expiration)],
  ['entry_S', 'Spot at entry', (t) => num(t.entry_S)],
  ['exit_S', 'Spot at exit', (t) => num(t.exit_S)],
  ['delta', 'Δ at entry', (t) => num(t.delta, 3)],
  ['iv', 'IV at entry', (t) => pct(t.iv, 1)],
  ['entry_premium', 'Entry premium / sh', (t) => num(t.entry_premium)],
  ['exit_cost', 'Exit cost / sh', (t) => num(t.exit_cost)],
  ['fees', 'Fees', (t) => money(t.fees, 2)],
  ['margin_at_entry', 'Margin at entry', (t) => money(t.margin_at_entry)],
  ['return_on_margin', 'Return on margin', (t) => pct(t.return_on_margin, 2)],
  ['stale_exit_price', 'Stale exit price', (t) => (t.stale_exit_price ? 'yes' : 'no')],
]

const PAGE = 100

/** A covered call sold the session its shares were bought back after a call-away. */
function ReentryMark() {
  return (
    <span
      title="Re-entry: sold the day the called-away shares were bought back"
      className="ml-1.5 rounded bg-accent-soft px-1 py-px font-sans text-[10px] font-medium text-accent"
    >
      re-entry
    </span>
  )
}

const SYMBOL_COL: Col = { k: 'symbol', label: 'Underlying', fmt: (t) => <span className="font-semibold">{t.symbol}</span> }

export function TradesTab({ run }: { run: BaseRun }) {
  const phone = useIsPhone()
  // covered calls on several holdings: show (and filter by) each trade's underlying
  const syms = useMemo(() => [...new Set(run.trades.map((t) => t.symbol).filter(Boolean))] as string[], [run])
  const multi = syms.length > 1
  const COLS = multi ? [BASE_COLS[0], SYMBOL_COL, ...BASE_COLS.slice(1)] : BASE_COLS
  const [sym, setSym] = useState<string | null>(null)
  const [side, setSide] = useState<'all' | 'win' | 'loss'>('all')
  const [reasons, setReasons] = useState<string[]>([])
  const [sort, setSort] = useState<{ k: SortKey; dir: 1 | -1 }>({ k: 'id', dir: 1 })
  const [open, setOpen] = useState<number | null>(null)
  const [limit, setLimit] = useState(PAGE)
  const allReasons = useMemo(() => [...new Set(run.trades.map((t) => t.exit_reason))], [run])

  const rows = useMemo(() => {
    const r = run.trades.filter(
      (t) =>
        (side === 'all' || (side === 'win' ? t.pnl > 0 : t.pnl <= 0)) &&
        (reasons.length === 0 || reasons.includes(t.exit_reason)) &&
        (!sym || t.symbol === sym),
    )
    const { k, dir } = sort
    return [...r].sort((a, b) => {
      const x = a[k] as number | string | null
      const y = b[k] as number | string | null
      if (x === y) return 0
      if (x === null || x === undefined) return 1
      if (y === null || y === undefined) return -1
      return (x < y ? -1 : 1) * dir
    })
  }, [run, side, reasons, sort, sym])

  const s = run.stats
  const total = rows.reduce((a, t) => a + t.pnl, 0)

  if (!run.trades.length) return <Card className="p-6 text-center text-sm text-muted">No trades in this run.</Card>

  return (
    <div className="flex flex-col gap-4">
      <Card>
        <div className="flex flex-wrap gap-x-5 gap-y-1 px-4 pt-3 text-xs text-muted">
          <span>Premium collected <b className="text-fg">{money(s.premium)}</b></span>
          <span>Fees <b className="text-fg">{money(s.fees)}</b></span>
          <span>Avg win <b className="text-pos">{money(s.avg_win)}</b></span>
          <span>Avg loss <b className="text-neg">{money(s.avg_loss)}</b></span>
          <span>Best <b className="text-pos">{money(s.best_trade)}</b></span>
          <span>Worst <b className="text-neg">{money(s.worst_trade)}</b></span>
          <span>Avg days held <b className="text-fg">{num(s.avg_days_held, 1)}</b></span>
        </div>
        <PnlBars run={run} />
      </Card>

      <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
        <div className="sm:w-64">
          <Segmented
            label="Winners or losers"
            size="sm"
            value={side}
            onChange={setSide}
            options={[
              { value: 'all', label: 'All' },
              { value: 'win', label: 'Winners' },
              { value: 'loss', label: 'Losers' },
            ]}
          />
        </div>
        <div className="-mx-3 flex gap-1.5 overflow-x-auto px-3 no-scrollbar sm:mx-0 sm:flex-wrap sm:px-0">
          {multi &&
            syms.map((x) => (
              <Chip key={`sym-${x}`} active={sym === x} onClick={() => setSym(sym === x ? null : x)}>
                {x}
              </Chip>
            ))}
          {allReasons.map((r) => (
            <Chip
              key={r}
              active={reasons.includes(r)}
              onClick={() => setReasons(reasons.includes(r) ? reasons.filter((x) => x !== r) : [...reasons, r])}
            >
              {r}
            </Chip>
          ))}
          {(reasons.length > 0 || sym) && (
            <button type="button" onClick={() => (setReasons([]), setSym(null))} className="min-h-9 px-2 text-xs text-accent sm:min-h-7">
              Clear
            </button>
          )}
        </div>
        <div className="text-xs text-muted sm:ml-auto sm:shrink-0">
          {rows.length} trade{rows.length === 1 ? '' : 's'} · <span className={signClass(total)}>{smoney(total)}</span>
        </div>
      </div>

      {phone ? (
        <div className="flex flex-col gap-2">
          {rows.slice(0, limit).map((t) => (
            <TradeCard key={t.id} t={t} run={run} multi={multi} open={open === t.id} onToggle={() => setOpen(open === t.id ? null : t.id)} />
          ))}
        </div>
      ) : (
        <Card className="overflow-hidden">
          <div className="max-h-[640px] overflow-auto">
            <table className="w-full text-sm tabular-nums">
              <thead className="sticky top-0 z-10 bg-panel">
                <tr className="border-b border-line">
                  {COLS.map((c) => (
                    <th
                      key={String(c.k)}
                      scope="col"
                      aria-sort={sort.k === c.k ? (sort.dir === 1 ? 'ascending' : 'descending') : undefined}
                      className={cx('px-2 py-0 text-xs font-medium whitespace-nowrap text-faint first:pl-4', c.right && 'text-right')}
                    >
                      <button
                        type="button"
                        onClick={() =>
                          setSort(sort.k === c.k ? { k: c.k, dir: sort.dir === 1 ? -1 : 1 } : { k: c.k, dir: c.k === 'pnl' ? -1 : 1 })
                        }
                        className={cx('inline-flex min-h-9 items-center gap-0.5 hover:text-fg', sort.k === c.k && 'text-fg')}
                      >
                        {c.label}
                        {sort.k === c.k && <span className="text-[10px]">{sort.dir === 1 ? '▲' : '▼'}</span>}
                      </button>
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {rows.slice(0, limit).map((t) => (
                  <Fragment key={t.id}>
                    <tr
                      onClick={() => setOpen(open === t.id ? null : t.id)}
                      className={cx(
                        'cursor-pointer border-b border-line transition-colors hover:bg-panel-2',
                        open === t.id && 'bg-panel-2',
                      )}
                      aria-expanded={open === t.id}
                    >
                      {COLS.map((c) => (
                        <td
                          key={String(c.k)}
                          className={cx('px-2 py-2 whitespace-nowrap first:pl-4', c.right && 'text-right', c.cls?.(t))}
                        >
                          {c.fmt(t)}
                        </td>
                      ))}
                    </tr>
                    {open === t.id && (
                      <tr className="border-b border-line bg-panel-2">
                        <td colSpan={COLS.length} className="px-4 py-3">
                          <Detail t={t} run={run} />
                        </td>
                      </tr>
                    )}
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}
      {rows.length > limit && (
        <button
          type="button"
          onClick={() => setLimit(limit + PAGE * 5)}
          className="min-h-10 rounded-lg border border-line text-sm text-muted hover:text-fg"
        >
          Show more ({rows.length - limit} hidden)
        </button>
      )}
    </div>
  )
}

function Detail({ t, run }: { t: Trade; run: BaseRun }) {
  return (
    <>
    <dl className="fade-in grid grid-cols-2 gap-x-6 gap-y-2 text-xs sm:grid-cols-3 lg:grid-cols-4">
      {DETAIL.map(([k, label, f]) => (
        <div key={String(k)} className="min-w-0">
          <dt className="text-faint">{label}</dt>
          <dd className={cx('truncate text-fg tabular-nums', k === 'contracts' && 'font-mono')} title={f(t)}>
            {f(t)}
          </dd>
        </div>
      ))}
    </dl>
    <TradeJournalLink run={run} t={t} />
    <TradeIntraday run={run} t={t} />{/* intraday tab: trade drawer path */}
    </>
  )
}

function TradeCard({ t, run, multi, open, onToggle }: { t: Trade; run: BaseRun; multi: boolean; open: boolean; onToggle: () => void }) {
  return (
    <div className={cx('rounded-xl border bg-panel', open ? 'border-line-strong' : 'border-line')}>
      <button type="button" onClick={onToggle} aria-expanded={open} className="flex w-full flex-col gap-1 px-3.5 py-3 text-left">
        <div className="flex items-center justify-between gap-2">
          <span className="text-xs text-faint">
            #{t.id}{t.symbol && multi ? ` · ${t.symbol}` : ''} · {shortDate(t.entry_date)} → {shortDate(t.exit_date)}
          </span>
          <span className={cx('text-base font-semibold tabular-nums', signClass(t.pnl))}>{smoney(t.pnl)}</span>
        </div>
        <div className="flex items-center justify-between gap-2 text-sm">
          <span className="truncate font-mono text-xs text-fg">
            {t.qty}× {t.legs}
            {t.entry_reason === 're-entry' && <ReentryMark />}
          </span>
          <span className={cx('shrink-0 text-xs tabular-nums', signClass(t.pnl_pct_premium))}>
            {pct(t.pnl_pct_premium, 0)} of prem.
          </span>
        </div>
        <div className="flex items-center justify-between gap-2 text-xs text-muted">
          <span className="truncate">{t.exit_reason}</span>
          <span className="flex shrink-0 items-center gap-1">
            {t.days_held}d · {t.dte} DTE
            <Icon name="chev" className={cx('size-3.5 transition-transform', open && 'rotate-180')} />
          </span>
        </div>
      </button>
      {open && (
        <div className="border-t border-line px-3.5 py-3">
          <Detail t={t} run={run} />
        </div>
      )}
    </div>
  )
}

function PnlBars({ run }: { run: BaseRun }) {
  const pal = usePalette()
  const phone = useIsPhone()
  const option = useMemo<ChartOption>(() => {
    const b = baseOption(pal, phone)
    return {
      ...b,
      grid: { ...b.grid, top: 12 },
      tooltip: {
        ...b.tooltip,
        formatter: (ps: { dataIndex: number }[]) => {
          const t = run.trades[ps[0].dataIndex]
          return `#${t.id} ${shortDate(t.entry_date)} · ${int(t.qty)}× ${t.legs}<br/><b style="color:${t.pnl >= 0 ? pal.pos : pal.neg}">${smoney(t.pnl)}</b> · ${t.exit_reason}`
        },
      },
      xAxis: {
        type: 'category',
        data: run.trades.map((t) => t.entry_date),
        ...axisStyle(pal),
        axisLabel: { color: pal.faint, hideOverlap: true, formatter: (v: string) => shortDate(v) },
      },
      yAxis: { type: 'value', ...axisStyle(pal, phone), axisLabel: { color: pal.faint, formatter: (v: number) => smoney(v) } },
      series: [
        {
          type: 'bar',
          data: run.trades.map((t) => ({ value: t.pnl, itemStyle: { color: t.pnl >= 0 ? pal.pos : pal.neg, borderRadius: 2 } })),
          barMaxWidth: 14,
        },
      ],
    }
  }, [run, pal, phone])
  return (
    <div className="px-2 pb-2">
      <EChart option={option} height={phone ? 150 : 180} />
    </div>
  )
}
