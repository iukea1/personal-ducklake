import { useEffect, useRef, useState } from 'react'
import { api } from '../../api'
import { useStore } from '../../store'
import { longDate, money, num, pct } from '../../lib/format'
import { pfRequest, sumWeights } from '../../lib/portfolio'
import type { CcPreviewRow, PfPreview } from '../../types'
import { DateInput } from '../builder/Steps'
import { PreviewBody, PreviewSkeleton } from '../Preview'
import { Banner, Card, cx, Icon, Skeleton, Spinner, Tile } from '../ui'
import { usePfRange, useHoldingColors } from './PfSteps'

function usePfPreview() {
  const pf = useStore((s) => s.pf)
  const overlay = useStore((s) => s.overlay)
  const overlayOn = useStore((s) => s.overlayOn)
  const asOf = useStore((s) => s.pfAsOf)
  const remember = useStore((s) => s.rememberSymbols)
  const [data, setData] = useState<PfPreview | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const ctl = useRef<AbortController | null>(null)
  const valid = !!pf && sumWeights(pf) <= 1 + 1e-6
  const body = pf ? pfRequest(pf, overlay, overlayOn) : null
  const key = valid ? JSON.stringify([body, asOf]) : null

  useEffect(() => {
    if (!key || !body) return
    setLoading(true)
    const t = setTimeout(() => {
      ctl.current?.abort()
      const c = new AbortController()
      ctl.current = c
      api
        .pfPreview(body, asOf, c.signal)
        .then((p) => {
          if (c.signal.aborted) return
          setData(p)
          useStore.setState({ pfCover: p.overlay_by_holding ?? null })
          setError(null)
          setLoading(false)
          // names for the holding rows in the builder
          remember(
            p.holdings
              .filter((h) => h.name && !useStore.getState().symbols[h.symbol])
              .map((h) => ({
                symbol: h.symbol, name: h.name, has_options: false, first_price_date: null, last_price_date: null,
                delisted_on: null,
              })),
          )
        })
        .catch((e: Error) => {
          if (e.name === 'AbortError') return
          setError(e.message)
          setLoading(false)
        })
    }, 400)
    return () => clearTimeout(t)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key])

  return { data, loading, error, valid }
}

export function SnapshotCard() {
  const { data, loading, error, valid } = usePfPreview()
  const asOf = useStore((s) => s.pfAsOf)
  const setAsOf = useStore((s) => s.setPfAsOf)
  const { lo, hi } = usePfRange()
  return (
    <Card className="overflow-hidden">
      <div className="flex flex-wrap items-end justify-between gap-x-3 gap-y-2 border-b border-line px-4 py-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <h2 className="text-sm font-semibold text-fg">Portfolio snapshot</h2>
            {loading && data && <Spinner className="size-3.5 text-accent" />}
          </div>
          <p className="text-xs text-faint">The account as if bought at that session’s close</p>
        </div>
        <div className="flex items-end gap-2">
          <div className="w-40">
            <DateInput label="As of" value={asOf ?? data?.date ?? hi} min={lo} max={hi} onChange={(v) => setAsOf(v)} />
          </div>
          <button
            type="button"
            onClick={() => setAsOf(null)}
            disabled={!asOf}
            className="h-10 rounded-md px-2 text-xs text-accent hover:bg-accent-soft disabled:text-faint disabled:hover:bg-transparent sm:h-9"
          >
            Latest
          </button>
        </div>
      </div>
      <div className={cx('p-4 transition-opacity duration-200', loading && data && 'opacity-60')}>
        {!valid ? (
          <Banner>Weights add up to more than 100%: fix them in Holdings to see the snapshot.</Banner>
        ) : error ? (
          <Banner tone="error">Snapshot failed: {error}</Banner>
        ) : !data ? (
          <SnapshotSkeleton />
        ) : (
          <SnapshotBody p={data} />
        )}
      </div>
    </Card>
  )
}

function SnapshotSkeleton() {
  return (
    <div className="grid gap-4 xl:grid-cols-2">
      <div className="flex flex-col gap-3">
        <Skeleton className="h-6" />
        <Skeleton className="h-[120px]" />
      </div>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
        {Array.from({ length: 5 }, (_, i) => (
          <Skeleton key={i} className="h-[66px]" />
        ))}
      </div>
    </div>
  )
}

function SnapshotBody({ p }: { p: PfPreview }) {
  const color = useHoldingColors()
  const overlayOn = useStore((s) => s.overlayOn)
  const overlay = useStore((s) => s.overlay)
  // a covered call is sized from the round lots held, not from the margin excess
  const covered = useStore((s) => !!s.meta?.structures.find((x) => x.name === s.overlay?.structure)?.portfolio_only)
  const pf = useStore((s) => s.pf)!
  const equity = p.capital
  const gross = p.stock_value / (equity || 1)
  const segs = [
    ...p.holdings.map((h, i) => ({ key: h.symbol, value: h.value, color: color(i) })),
    ...(p.cash > 0.5 ? [{ key: 'Cash', value: p.cash, color: 'var(--bench)' }] : []),
  ]
  const total = segs.reduce((a, s) => a + s.value, 0) || 1
  return (
    <div className="flex flex-col gap-5">
      <div className="grid gap-4 xl:grid-cols-[minmax(0,1.1fr)_minmax(0,1fr)]">
        <div className="flex min-w-0 flex-col gap-3">
          <div className="flex flex-wrap items-baseline gap-x-2 text-sm">
            <span className="font-semibold text-fg">{money(equity)}</span>
            <span className="text-muted">on {longDate(p.date)}</span>
            {p.loan > 0 && <span className="text-xs text-warn">· {money(p.loan)} on margin</span>}
          </div>
          <div className="flex h-3.5 w-full overflow-hidden rounded-full bg-raised" role="img" aria-label="Allocation">
            {segs.map((s) => (
              <div
                key={s.key}
                title={`${s.key} ${pct(s.value / total, 1)}`}
                className="h-full border-r border-panel last:border-r-0"
                style={{ width: `${(s.value / total) * 100}%`, background: s.color }}
              />
            ))}
          </div>
          <ul className="flex flex-col divide-y divide-line rounded-lg border border-line bg-panel-2">
            {p.holdings.map((h, i) => (
              <li key={h.symbol} className="flex items-center gap-2.5 px-3 py-2">
                <span className="size-2.5 shrink-0 rounded-sm" style={{ background: color(i) }} aria-hidden="true" />
                <div className="min-w-0 flex-1">
                  <div className="flex items-baseline gap-2">
                    <span className="text-sm font-semibold text-fg">{h.symbol}</span>
                    <span className="truncate text-xs text-muted">{h.name}</span>
                  </div>
                  <div className="text-xs text-faint tabular-nums">
                    {num(h.shares, h.shares < 10 ? 3 : 1)} sh × {h.price === null ? '—' : num(h.price)}
                  </div>
                </div>
                <div className="text-right tabular-nums">
                  <div className="text-sm text-fg">{money(h.value)}</div>
                  <div className="text-xs text-faint">{pct(h.value / (equity || 1), 1)}</div>
                </div>
              </li>
            ))}
            <li className="flex items-center gap-2.5 px-3 py-2">
              <span className="size-2.5 shrink-0 rounded-sm bg-[var(--bench)]" aria-hidden="true" />
              <div className="min-w-0 flex-1 text-sm font-semibold text-fg">{p.loan > 0 ? 'Margin loan' : 'Cash'}</div>
              <div className="text-right tabular-nums">
                <div className={cx('text-sm', p.loan > 0 ? 'text-warn' : 'text-fg')}>{money(p.loan > 0 ? -p.loan : p.cash)}</div>
                <div className="text-xs text-faint">{pct((p.loan > 0 ? -p.loan : p.cash) / (equity || 1), 1)}</div>
              </div>
            </li>
          </ul>
        </div>

        <div className="grid min-w-0 grid-cols-2 content-start gap-2 sm:grid-cols-3 xl:grid-cols-2">
          <Tile label="Stock value" value={money(p.stock_value)} sub={`${num(gross)}× equity`} />
          {p.loan > 0 ? (
            <Tile label="Margin loan" value={money(p.loan)} tone="neg" sub={`T-bill + ${pct(pf.margin_spread, 2)}`} />
          ) : (
            <Tile label="Cash" value={money(p.cash)} sub={pf.interest_on_cash ? 'earns T-bills' : 'no interest'} />
          )}
          <Tile label="Initial req." value={money(p.requirement.stock_initial)} sub="to open the stock" />
          <Tile label="Maintenance req." value={money(p.requirement.stock_maintenance)} sub="margin call below this" />
          <Tile
            className="col-span-2 sm:col-span-2 xl:col-span-2"
            label="Buying-power excess"
            value={money(p.buying_power_excess)}
            tone={p.buying_power_excess < 0 ? 'neg' : ''}
            sub={overlayOn && !covered ? 'what the overlay sizes from' : 'equity − initial requirement'}
          />
        </div>
      </div>

      {overlayOn && overlay && (
        <div className="border-t border-line pt-4">
          <div className="mb-3 flex items-center gap-2">
            <h3 className="text-sm font-semibold text-fg">Overlay trade</h3>
            <span className="text-xs text-faint">{covered ? 'one call per 100 shares of each holding' : 'sized from the shared account'}</span>
          </div>
          {covered && p.overlay_by_holding && p.overlay_by_holding.length > 0 && <CoverTable rows={p.overlay_by_holding} />}
          {!p.overlay ? (
            <PreviewSkeleton />
          ) : p.overlay.ok ? (
            <PreviewBody p={p.overlay} ticker={p.overlay_symbol ?? overlay.ticker} sizedAt={covered ? 'from shares' : 'from excess'} />
          ) : (
            <Banner>
              <div className="font-medium">No overlay trade on {longDate(p.overlay.date)}</div>
              <div className="text-muted">{p.overlay.reason}</div>
            </Banner>
          )}
        </div>
      )}

      {p.warnings.length > 0 && (
        <ul className="flex flex-col gap-1.5">
          {p.warnings.map((w) => (
            <li key={w} className="flex items-start gap-2 rounded-lg border border-warn/40 bg-warn/10 px-3 py-2 text-sm text-fg">
              <Icon name="warn" className="mt-0.5 size-4 shrink-0 text-warn" />
              <span className="min-w-0">{w}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

/** Covered call on several holdings: the contracts each one would sell on the snapshot session. */
function CoverTable({ rows }: { rows: CcPreviewRow[] }) {
  const total = rows.reduce((a, r) => a + r.contracts, 0)
  const prem = rows.reduce((a, r) => a + (r.premium || 0), 0)
  return (
    <div className="mb-4 overflow-x-auto rounded-lg border border-line">
      <table className="w-full text-sm tabular-nums" aria-label="Covered calls per holding">
        <thead>
          <tr className="border-b border-line text-xs text-faint">
            <th scope="col" className="px-3 py-1.5 text-left font-medium">Holding</th>
            <th scope="col" className="px-2 py-1.5 text-right font-medium">Shares</th>
            <th scope="col" className="px-2 py-1.5 text-right font-medium">Calls</th>
            <th scope="col" className="px-2 py-1.5 text-left font-medium">Call</th>
            <th scope="col" className="px-2 py-1.5 text-right font-medium">Δ</th>
            <th scope="col" className="px-2 py-1.5 text-right font-medium">Credit</th>
            <th scope="col" className="px-3 py-1.5 text-right font-medium">Premium</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.symbol} className="border-b border-line last:border-b-0">
              <td className="px-3 py-1.5 font-semibold text-fg">{r.symbol}</td>
              <td className="px-2 py-1.5 text-right text-muted">{num(r.shares, 0)}</td>
              <td className={cx('px-2 py-1.5 text-right', r.contracts ? 'text-fg' : 'text-faint')}>{r.contracts}</td>
              {r.contract && r.contracts > 0 ? (
                <>
                  <td className="px-2 py-1.5 font-mono text-xs whitespace-nowrap text-fg">
                    {num(r.strike ?? 0)}C {r.expiration ? r.expiration.slice(5) : ''} · {r.dte}d
                  </td>
                  <td className="px-2 py-1.5 text-right text-muted">{num(r.delta ?? 0, 2)}</td>
                  <td className="px-2 py-1.5 text-right text-muted">{num(r.credit ?? 0)}</td>
                  <td className="px-3 py-1.5 text-right text-fg">{money(r.premium)}</td>
                </>
              ) : (
                <td colSpan={4} className="px-2 py-1.5 text-xs text-faint">
                  {r.reason ?? 'no call'}
                </td>
              )}
            </tr>
          ))}
          <tr className="border-t border-line-strong text-xs">
            <td className="px-3 py-1.5 font-semibold text-fg">Total</td>
            <td />
            <td className="px-2 py-1.5 text-right font-semibold text-fg">{total}</td>
            <td colSpan={3} />
            <td className="px-3 py-1.5 text-right font-semibold text-fg">{money(prem)}</td>
          </tr>
        </tbody>
      </table>
    </div>
  )
}
