import { useMemo } from 'react'
import { Card, ErrorBox, H2, Loading, Note, Stat, Table, td, tdR, th, thR } from '../components/ui'
import { EChart, useIsPhone } from '../components/EChart'
import { bpOption, optionsPnlOption } from '../lib/charts'
import { int, kmoney, longDate, money, num, pct, shortDate } from '../lib/format'
import { api, cached } from '../lib/api'
import { useAsync } from '../lib/useAsync'
import type { Capacity, JournalPage, Run } from '../lib/types'

export function Audit({ run, trade, onTrade }: { run: Run; trade: number | null; onTrade: (id: number) => void }) {
  const phone = useIsPhone()
  const m = run.report?.metrics ?? {}
  const n = (k: string) => (typeof m[k] === 'number' ? (m[k] as number) : null)
  const bp = useMemo(() => bpOption(run, phone), [run, phone])
  const op = useMemo(() => optionsPnlOption(run, phone), [run, phone])
  const st = run.stats
  return (
    <div className="grid gap-4">
      <JournalCard run={run} trade={trade} onTrade={onTrade} />

      <Card>
        <H2 sub={`Daily returns, ${n('sessions') ?? run.series.date.length} sessions (QuantStats, 252 a year).`}>Risk</H2>
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-4">
          <Stat label="Worst day" value={pct(n('worst_day'), 2)} tone="loss" />
          <Stat label="1-day VaR 95%" value={pct(n('var_95'), 2)} sub={`CVaR ${pct(n('cvar_95'), 2)}`} />
          <Stat label="Longest drawdown" value={`${int(n('longest_dd_days'))} days`} />
          <Stat label="Ulcer index" value={num(n('ulcer_index'), 3)} />
          <Stat label="Beta to benchmark" value={num(n('beta'), 2)} sub={`R² ${num(n('r_squared'), 2)}`} />
          <Stat label="Sharpe (with T-bill)" value={num(n('sharpe'), 2)} sub={`rf ${pct(run.report?.rf ?? null, 2)}`} />
          <Stat label="Chance Sharpe > 0" value={pct(n('prob_sharpe'), 0)} />
          <Stat label="Skew / kurtosis" value={`${num(n('skew'), 2)} / ${num(n('kurtosis'), 1)}`} />
        </div>
      </Card>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <H2 sub={`Requirement / equity. Average ${pct(st.avg_bp_util, 0)}, peak ${pct(st.max_bp_util, 0)}.`}>Buying power used</H2>
          <EChart option={bp} height={220} label="Buying power used over time" />
        </Card>
        <Card>
          <H2 sub="Net of fees.">Options P&amp;L over time</H2>
          <EChart option={op} height={220} label="Options profit and loss over time" />
        </Card>
      </div>

      <CapacityCard run={run} />

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <H2 sub="Every rule the engine applied, as it recorded them.">Assumptions</H2>
          <dl className="grid gap-2 text-sm">
            {run.rules.map((r, i) => (
              <div key={i} className="border-b border-rule pb-2 last:border-0">
                <dt className="font-semibold text-ink">{r.rule}</dt>
                <dd className="text-muted">{r.setting}</dd>
              </div>
            ))}
          </dl>
        </Card>
        <DataQuality run={run} />
      </div>
    </div>
  )
}

function JournalCard({ run, trade, onTrade }: { run: Run; trade: number | null; onTrade: (id: number) => void }) {
  const trades = run.trades
  const worst = trades.length ? trades.reduce((a, b) => (b.pnl < a.pnl ? b : a)) : null
  const id = trade ?? worst?.id ?? null
  const rowsOfTrade = trades.filter((t) => t.id === id)
  const tradePnl = rowsOfTrade.reduce((s, t) => s + t.pnl, 0)
  const j = useAsync<JournalPage>(id === null || !run.journal_summary ? null : `${run.id}:${id}`, () =>
    cached(`journal:${run.id}:${id}`, () => api.journal(run.id, id as number)))
  const sum = j.data ? j.data.rows.reduce((s, r) => s + (r.cash_delta ?? 0), 0) : null
  const matches = sum !== null && Math.abs(sum - tradePnl) < 0.005
  const t0 = rowsOfTrade[0]
  return (
    <Card tour="journal">
      <H2 sub="Every cash movement behind one option trade, from the run's audit journal.">Trade journal</H2>
      {!trades.length && <p className="text-sm text-muted">This run has no option trades.</p>}
      {!!trades.length && (
        <>
          <label className="block text-sm font-semibold text-ink" htmlFor="trade-pick">
            Trade
          </label>
          <select
            id="trade-pick"
            className="mt-1 min-h-11 w-full rounded-lg border border-rule bg-white px-3 text-[15px] sm:w-auto"
            value={id ?? ''}
            onChange={(e) => onTrade(Number(e.target.value))}
          >
            {[...new Map(trades.map((t) => [t.id, t])).values()].map((t) => (
              <option key={t.id} value={t.id}>
                #{t.id} {t.symbol ?? ''} {t.legs} {shortDate(t.entry_date)} to {shortDate(t.exit_date)}: {money(t.pnl, 2)}
                {worst && t.id === worst.id ? ' (worst)' : ''}
              </option>
            ))}
          </select>
          {t0 && (
            <p className="num mt-2 text-sm text-muted">
              {t0.qty} × {t0.contracts ?? t0.legs}, opened {longDate(t0.entry_date)} at {money(t0.entry_premium, 2)}, closed{' '}
              {longDate(t0.exit_date)} at {money(t0.exit_cost, 2)} ({t0.exit_reason}){t0.entry_reason === 'roll' ? ', opened by a roll' : ''}.
            </p>
          )}
          {!run.journal_summary && (
            <div className="mt-3">
              <Note tone="warn">This run was saved before audit journals existed. Run its plan again to get one.</Note>
            </div>
          )}
          {j.loading && <Loading what="Reading the journal" />}
          {j.error && <ErrorBox error={j.error} />}
          {j.data && (
            <div className="mt-3">
              <Table label={`Journal rows of trade ${id}`}>
                <thead>
                  <tr>
                    <th className={th}>Date</th>
                    <th className={th}>Row</th>
                    <th className={th}>Action</th>
                    <th className={thR}>Qty</th>
                    <th className={thR}>Price</th>
                    <th className={thR}>Cash</th>
                    <th className={th}>Why</th>
                  </tr>
                </thead>
                <tbody>
                  {j.data.rows.map((r) => (
                    <tr key={`${r.date}-${r.seq}`}>
                      <td className={td}>{shortDate(r.date)}</td>
                      <td className={td}>{r.kind.replace('_', ' ')}</td>
                      <td className={td}>{r.action ?? r.reason ?? ''}</td>
                      <td className={tdR}>{r.qty ?? ''}</td>
                      <td className={tdR}>{r.price === null ? '' : money(r.price, 2)}</td>
                      <td className={`${tdR} ${(r.cash_delta ?? 0) > 0 ? 'text-gain' : (r.cash_delta ?? 0) < 0 ? 'text-loss' : 'text-muted'}`}>
                        {money(r.cash_delta ?? 0, 2)}
                      </td>
                      <td className={`${td} max-w-[22rem] whitespace-normal text-xs text-muted`}>{r.rule ?? r.detail ?? ''}</td>
                    </tr>
                  ))}
                </tbody>
                <tfoot>
                  <tr>
                    <td className={`${td} font-semibold`} colSpan={5}>
                      Sum of {j.data.rows.length} rows
                    </td>
                    <td className={`${tdR} font-bold ${(sum ?? 0) >= 0 ? 'text-gain' : 'text-loss'}`} data-testid="journal-sum">
                      {money(sum, 2)}
                    </td>
                    <td className={td} />
                  </tr>
                </tfoot>
              </Table>
              <p className={`mt-2 text-sm font-semibold ${matches ? 'text-gain' : 'text-loss'}`} role="status">
                {matches
                  ? `Matches the trade's P&L of ${money(tradePnl, 2)} to the cent.`
                  : `Does not match the trade's P&L of ${money(tradePnl, 2)}: difference ${money((sum ?? 0) - tradePnl, 2)}.`}
              </p>
            </div>
          )}
        </>
      )}
    </Card>
  )
}

function CapacityCard({ run }: { run: Run }) {
  const st = run.stats
  const c = useAsync<Capacity>(run.trades.length ? run.id : null, () => cached(`capacity:${run.id}`, () => api.capacity(run.id)))
  const med = st.capacity_median ?? c.data?.linear_estimate?.median ?? null
  const p5 = st.capacity_p5 ?? c.data?.linear_estimate?.p5 ?? null
  return (
    <Card>
      <H2 sub="How big an account could run this before its orders become a large share of what trades.">Capacity</H2>
      {!run.trades.length ? (
        <p className="text-sm text-muted">No option trades, so no capacity limit from options.</p>
      ) : (
        <>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
            <Stat label="Typical entry fits up to" value={kmoney(med)} sub="median entry, linear estimate" />
            <Stat label="Thinnest 5% of entries" value={kmoney(p5)} sub="capital where they bind" />
            <Stat label="Median contracts per entry" value={num(c.data?.median_entry_units ?? null, 0)} sub={`at ${kmoney(c.data?.capital ?? null)}`} />
          </div>
          {c.loading && <Loading what="Reading capacity" />}
          {c.data?.frictions && (
            <p className="mt-2 text-xs text-muted">
              Assumes fills of at most {pct(c.data.frictions.max_volume_pct, 0)} of a day's volume and an impact coefficient of{' '}
              {num(c.data.frictions.impact_coef, 4)} ({c.data.frictions.source}).
            </p>
          )}
          {c.error && <p className="mt-2 text-xs text-muted">Capacity plan unavailable: {c.error}</p>}
        </>
      )}
    </Card>
  )
}

function DataQuality({ run }: { run: Run }) {
  const dq = run.data_quality ?? {}
  const js = (run.journal_summary ?? null) as Record<string, unknown> | null
  const show = (v: unknown) =>
    typeof v === 'number' ? (Number.isInteger(v) ? int(v) : num(v, 4)) : Array.isArray(v) ? v.join(', ') : v === null || v === undefined ? '—' : String(v)
  const keys = Object.keys(dq).filter((k) => !['sectors', 'sector_sources'].includes(k) && typeof dq[k] !== 'object')
  return (
    <Card>
      <H2 sub="What the engine counted while it ran, and whether the books balance.">Data quality</H2>
      {js && (
        <div className="mb-3">
          <Note tone={js.ok ? 'soft' : 'warn'}>
            <span className={js.ok ? 'text-gain font-semibold' : 'text-warn font-semibold'}>
              {js.ok ? 'Journal reconciles' : 'Journal does not reconcile'}
            </span>
            <span className="text-muted">
              {' '}
              {int(js.rows as number)} rows over {int(js.days as number)} sessions; largest daily cash residual{' '}
              {money(js.cash_residual_max as number, 2)}, largest trade P&amp;L residual {money(js.trade_pnl_residual_max as number, 2)} (tolerance{' '}
              {money(js.tolerance as number, 2)}).
            </span>
          </Note>
        </div>
      )}
      <dl className="num grid grid-cols-1 gap-x-4 gap-y-1 text-sm sm:grid-cols-2">
        {keys.map((k) => (
          <div key={k} className="flex justify-between gap-3 border-b border-rule py-1.5">
            <dt className="text-muted">{k.replace(/_/g, ' ')}</dt>
            <dd className="text-right font-medium">{show(dq[k])}</dd>
          </div>
        ))}
      </dl>
    </Card>
  )
}
