import { useMemo } from 'react'
import { Button, Card, ErrorBox, H2, Hypo, Loading, Stat, Table, td, tdR, th, thR } from '../components/ui'
import { EChart, useIsPhone } from '../components/EChart'
import { drawdownOption, histogramOption } from '../lib/charts'
import { MONTHS, int, money, num, pct, shortDate, smoney, spct } from '../lib/format'
import { api, cached } from '../lib/api'
import { useAsync } from '../lib/useAsync'
import type { Context, Regimes, Run } from '../lib/types'

const MOOD: Record<string, { label: string; text: string }> = {
  '<15': { label: 'Calm', text: 'VIX under 15' },
  '15-20': { label: 'Normal', text: 'VIX 15 to 20' },
  '20-30': { label: 'Nervous', text: 'VIX 20 to 30' },
  '≥30': { label: 'Fearful', text: 'VIX 30 or more' },
  'n/a': { label: 'Unknown', text: 'no VIX data' },
}

export function Breakdown({ run, ctx, onAudit }: { run: Run; ctx: Context; onAudit: (tradeId: number) => void }) {
  const phone = useIsPhone()
  const bench = ctx.brief.bench_symbol
  const st = run.stats
  const m = run.report?.metrics ?? {}
  const dd = useMemo(() => drawdownOption(run, bench, phone), [run, bench, phone])
  const hist = useMemo(() => histogramOption(run, phone), [run, phone])
  const latest = [...run.trades].sort((a, b) => (a.exit_date < b.exit_date ? 1 : -1)).slice(0, 10)
  const num0 = (k: string) => (typeof m[k] === 'number' ? (m[k] as number) : null)
  return (
    <div className="grid gap-4">
      <Card tour="stats">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-[17px] font-semibold">This plan vs {bench}</h2>
          <Hypo />
        </div>
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-4">
          <Stat label="Total return" value={spct(st.total_return, 1)} sub={`${bench} ${spct(st.bench_total_return, 1)}`} tone={(st.total_return ?? 0) >= (st.bench_total_return ?? 0) ? 'gain' : 'loss'} />
          <Stat label="Yearly (CAGR)" value={spct(st.cagr, 1)} sub={`${bench} ${spct(st.bench_cagr, 1)}`} />
          <Stat label="Max drawdown" value={pct(st.max_drawdown, 1)} sub={`${bench} ${pct(st.bench_max_drawdown, 1)}`} tone="loss" />
          <Stat label="Sharpe (rf 0)" value={num(st.sharpe, 2)} sub={`${bench} ${num(st.bench_sharpe, 2)}`} />
          <Stat label="Sortino (rf 0)" value={num(st.sortino, 2)} sub={`${bench} ${num(st.bench_sortino, 2)}`} />
          <Stat label="Volatility" value={pct(st.volatility, 1)} sub={`${bench} ${pct(st.bench_volatility, 1)}`} />
          <Stat label="Worst month" value={pct(num0('worst_month'), 1)} sub={`best ${pct(num0('best_month'), 1)}`} />
          <Stat label="Option trades" value={int(st.trades)} sub={`${pct(st.win_rate, 0)} won`} />
        </div>
      </Card>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <H2 sub="How far below its previous high each one was, day by day.">Drawdowns</H2>
          <EChart option={dd} height={240} label={`Drawdown of this plan vs ${bench}`} />
        </Card>
        <Card>
          <H2 sub="Each closed option trade's profit or loss, net of fees.">Trade results</H2>
          {run.trades.length ? <EChart option={hist} height={240} label="Histogram of trade profit and loss" /> : <p className="text-sm text-muted">No option trades.</p>}
        </Card>
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <MarketMood runId={run.id} />
        <Card>
          <H2 sub="Why each option position was closed.">Exit reasons</H2>
          {run.exit_reasons.length ? (
            <Table label="Exit reasons">
              <thead>
                <tr>
                  <th className={th}>Reason</th>
                  <th className={thR}>Trades</th>
                  <th className={thR}>P&amp;L</th>
                </tr>
              </thead>
              <tbody>
                {run.exit_reasons.map((r) => (
                  <tr key={r.reason}>
                    <td className={td}>{r.reason}</td>
                    <td className={tdR}>{r.count}</td>
                    <td className={`${tdR} ${r.pnl >= 0 ? 'text-gain' : 'text-loss'}`}>{smoney(r.pnl)}</td>
                  </tr>
                ))}
              </tbody>
            </Table>
          ) : (
            <p className="text-sm text-muted">No closed option trades.</p>
          )}
        </Card>
      </div>

      <ByUnderlying run={run} />

      <Card>
        <H2 sub="Monthly returns of this plan.">Month by month</H2>
        <MonthGrid run={run} />
      </Card>

      <Card tour="latest-trades">
        <H2 sub="The ten most recent closed option trades. Audit opens every journal row behind one.">Latest trades</H2>
        {latest.length ? (
          <Table label="Latest trades">
            <thead>
              <tr>
                <th className={th}>#</th>
                <th className={th}>Opened</th>
                <th className={th}>Closed</th>
                <th className={th}>Legs</th>
                <th className={thR}>Qty</th>
                <th className={th}>Exit</th>
                <th className={thR}>P&amp;L</th>
                <th className={th}>
                  <span className="sr-only">Audit</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {latest.map((t) => (
                <tr key={`${t.id}-${t.exit_date}`}>
                  <td className={td}>{t.id}</td>
                  <td className={td}>{shortDate(t.entry_date)}</td>
                  <td className={td}>{shortDate(t.exit_date)}</td>
                  <td className={td}>{t.symbol && t.symbol !== t.legs ? `${t.symbol} ${t.legs}` : t.legs}</td>
                  <td className={tdR}>{t.qty}</td>
                  <td className={td}>{t.exit_reason}</td>
                  <td className={`${tdR} font-semibold ${t.pnl >= 0 ? 'text-gain' : 'text-loss'}`}>{money(t.pnl, 2)}</td>
                  <td className={td}>
                    <Button variant="ghost" className="!min-h-11 !px-2 text-sm" onClick={() => onAudit(t.id)} aria-label={`Audit trade ${t.id}`}>
                      Audit
                    </Button>
                  </td>
                </tr>
              ))}
            </tbody>
          </Table>
        ) : (
          <p className="text-sm text-muted">No closed option trades.</p>
        )}
      </Card>
    </div>
  )
}

function MarketMood({ runId }: { runId: string }) {
  const r = useAsync<Regimes>(runId, () => cached(`regimes:${runId}`, () => api.regimes(runId)))
  return (
    <Card tour="mood">
      <H2 sub="Option trades grouped by the VIX close on the day they opened. P&L sums to all closed trades.">Market mood</H2>
      {r.loading && <Loading />}
      {r.error && <ErrorBox error={r.error} />}
      {r.data && (
        <>
          <Table label="Trades by market mood">
            <thead>
              <tr>
                <th className={th}>Mood at entry</th>
                <th className={thR}>Trades</th>
                <th className={thR}>Won</th>
                <th className={thR}>P&amp;L</th>
                <th className={thR}>Avg</th>
              </tr>
            </thead>
            <tbody>
              {r.data.dimensions.vix.map((row) => (
                <tr key={row.bucket}>
                  <td className={td}>
                    <span className="font-semibold">{MOOD[row.bucket]?.label ?? row.bucket}</span>
                    <span className="block text-xs text-muted">{MOOD[row.bucket]?.text ?? ''}</span>
                  </td>
                  <td className={tdR}>{row.trades}</td>
                  <td className={tdR}>{pct(row.win_rate, 0)}</td>
                  <td className={`${tdR} ${row.pnl >= 0 ? 'text-gain' : 'text-loss'}`}>{smoney(row.pnl)}</td>
                  <td className={tdR}>{smoney(row.avg_pnl)}</td>
                </tr>
              ))}
              <tr>
                <td className={`${td} font-semibold`}>All</td>
                <td className={`${tdR} font-semibold`}>{r.data.total.trades}</td>
                <td className={`${tdR} font-semibold`}>{pct(r.data.total.win_rate, 0)}</td>
                <td className={`${tdR} font-semibold`}>{smoney(r.data.total.pnl)}</td>
                <td className={tdR} />
              </tr>
            </tbody>
          </Table>
          {r.data.dimensions.vix.some((x) => x.trades > 0 && x.trades < 5) && (
            <p className="mt-2 text-xs text-muted">Rows with fewer than 5 trades say little on their own.</p>
          )}
        </>
      )}
    </Card>
  )
}

/**
 * Portfolio runs and option books on several underlyings: what each holding ended at, and the option trades per
 * underlying (covered calls add premium, call-aways and shares from `cc_holdings`). Hidden for a one-ticker run.
 */
function ByUnderlying({ run }: { run: Run }) {
  const pf = run.kind === 'portfolio'
  const groups = new Map<string, { n: number; won: number; pnl: number }>()
  for (const t of run.trades) {
    const s = t.symbol || String((run.config as Record<string, unknown>).ticker ?? '')
    const g = groups.get(s) ?? { n: 0, won: 0, pnl: 0 }
    g.n += 1
    g.won += t.pnl > 0 ? 1 : 0
    g.pnl += t.pnl
    groups.set(s, g)
  }
  const cc = new Map((run.cc_holdings ?? []).filter((h) => h.symbol !== 'TOTAL').map((h) => [h.symbol, h]))
  const w = run.holdings_series?.weights ?? {}
  const lastW = (s: string) => {
    const a = w[s]
    return a && a.length ? a[a.length - 1] : null
  }
  const holdings = pf ? Object.keys(w).filter((s) => s !== 'cash' && s !== 'options') : []
  const syms = [...new Set([...holdings, ...groups.keys()])]
  if (!pf && groups.size < 2) return null
  const hasCC = cc.size > 0
  return (
    <Card>
      <H2 sub={pf ? 'Each holding’s weight at the end, and the option trades written on it (closed trades, net of fees).' : 'Closed option trades per underlying, net of fees.'}>
        By {pf ? 'holding' : 'underlying'}
      </H2>
      <Table label="Results by underlying">
        <thead>
          <tr>
            <th className={th}>Symbol</th>
            {pf && <th className={thR}>Weight at end</th>}
            <th className={thR}>Option trades</th>
            <th className={thR}>Won</th>
            <th className={thR}>Options P&amp;L</th>
            {hasCC && <th className={thR}>Premium sold</th>}
            {hasCC && <th className={thR}>Called away</th>}
            {hasCC && <th className={thR}>Dividends</th>}
            {hasCC && <th className={thR}>Shares end</th>}
          </tr>
        </thead>
        <tbody>
          {syms.map((s) => {
            const g = groups.get(s)
            const c = cc.get(s)
            return (
              <tr key={s}>
                <td className={`${td} font-semibold`}>
                  {s}
                  {c?.never_traded && <span className="block text-xs font-normal text-warn">{c.never_traded}</span>}
                </td>
                {pf && <td className={tdR}>{pct(lastW(s), 1)}</td>}
                <td className={tdR}>{g?.n ?? 0}</td>
                <td className={tdR}>{g ? pct(g.won / g.n, 0) : '—'}</td>
                <td className={`${tdR} ${(g?.pnl ?? 0) >= 0 ? 'text-gain' : 'text-loss'}`}>{g ? smoney(g.pnl) : '—'}</td>
                {hasCC && <td className={tdR}>{c ? money(c.premium as number) : '—'}</td>}
                {hasCC && <td className={tdR}>{c ? `${c.called_away} (${int(c.shares_called_away as number)} sh)` : '—'}</td>}
                {hasCC && <td className={tdR}>{c ? money(c.dividends as number) : '—'}</td>}
                {hasCC && <td className={tdR}>{c ? num(c.shares_end as number, 0) : '—'}</td>}
              </tr>
            )
          })}
          {pf && (
            <tr>
              <td className={`${td} text-muted`}>Cash</td>
              <td className={tdR}>{pct(lastW('cash'), 1)}</td>
              <td className={td} colSpan={hasCC ? 7 : 3} />
            </tr>
          )}
        </tbody>
      </Table>
      {pf && !run.trades.length && <p className="mt-2 text-sm text-muted">No options overlay, or it opened no trades.</p>}
    </Card>
  )
}

function MonthGrid({ run }: { run: Run }) {
  const years = [...new Set(run.monthly.map((m) => m.year))].sort()
  const get = (y: number, m: number) => run.monthly.find((x) => x.year === y && x.month === m)?.ret
  const cell = (v: number | undefined) => {
    if (v === undefined || v === null) return 'text-muted'
    const a = Math.min(1, Math.abs(v) / 0.08)
    if (v >= 0) return a > 0.5 ? 'bg-gain-soft text-gain font-semibold' : 'text-gain'
    return a > 0.5 ? 'bg-loss-soft text-loss font-semibold' : 'text-loss'
  }
  const yearRet = Object.fromEntries(run.yearly.map((y) => [y.year, y.ret]))
  return (
    <Table label="Monthly returns">
      <thead>
        <tr>
          <th className={th}>Year</th>
          {MONTHS.map((m) => (
            <th key={m} className={thR}>
              {m}
            </th>
          ))}
          <th className={thR}>Year</th>
        </tr>
      </thead>
      <tbody>
        {years.map((y) => (
          <tr key={y}>
            <td className={`${td} font-semibold`}>{y}</td>
            {MONTHS.map((_, i) => {
              const v = get(y, i + 1)
              return (
                <td key={i} className={`${tdR} ${cell(v)}`}>
                  {v === undefined ? '' : spct(v, 1)}
                </td>
              )
            })}
            <td className={`${tdR} font-semibold ${(yearRet[y] ?? 0) >= 0 ? 'text-gain' : 'text-loss'}`}>{spct(yearRet[y], 1)}</td>
          </tr>
        ))}
      </tbody>
    </Table>
  )
}
