import { useState } from 'react'
import { api } from '../../api'
import { int, money, num, signClass, smoney } from '../../lib/format'
import { runSlug } from '../../lib/portfolio'
import type { BaseRun, Run } from '../../types'
import { Button, Card, CardHeader, cx, Icon, Tile } from '../ui'

/* ----------------------------------------------------------------------------------------- exit reasons */

export function ExitsTab({ run }: { run: Run }) {
  const rows = [...run.exit_reasons].sort((a, b) => b.count - a.count)
  const maxCount = Math.max(1, ...rows.map((r) => r.count))
  const maxPnl = Math.max(1, ...rows.map((r) => Math.abs(r.pnl)))
  if (!rows.length) return <Card className="p-6 text-center text-sm text-muted">No closed trades.</Card>
  return (
    <Card>
      <CardHeader title="Exit reasons" sub="How trades ended, and what each kind of exit made or lost in total" />
      <div className="flex flex-col divide-y divide-line px-4 pb-2">
        {rows.map((r) => (
          <div key={r.reason} className="grid grid-cols-1 gap-2 py-3 sm:grid-cols-[minmax(0,14rem)_minmax(0,1fr)_minmax(0,1fr)] sm:items-center sm:gap-4">
            <div className="text-sm font-medium text-fg">{r.reason}</div>
            <div className="flex items-center gap-2">
              <div className="h-2 flex-1 overflow-hidden rounded-full bg-raised">
                <div className="h-full rounded-full bg-accent" style={{ width: `${(r.count / maxCount) * 100}%` }} />
              </div>
              <span className="w-24 text-right text-xs text-muted tabular-nums">
                {r.count} trade{r.count === 1 ? '' : 's'}
              </span>
            </div>
            <div className="flex items-center gap-2">
              <div className="relative h-2 flex-1 rounded-full bg-raised">
                <div className="absolute top-0 bottom-0 left-1/2 w-px bg-line-strong" />
                <div
                  className={cx('absolute top-0 h-full rounded-full', r.pnl >= 0 ? 'bg-pos' : 'bg-neg')}
                  style={
                    r.pnl >= 0
                      ? { left: '50%', width: `${(r.pnl / maxPnl) * 50}%` }
                      : { right: '50%', width: `${(-r.pnl / maxPnl) * 50}%` }
                  }
                />
              </div>
              <span className={cx('w-24 text-right text-sm font-semibold tabular-nums', signClass(r.pnl))}>
                {smoney(r.pnl)}
              </span>
            </div>
          </div>
        ))}
      </div>
    </Card>
  )
}

/* ----------------------------------------------------------------------------------------- data & rules */

const DQ: [string, string, string][] = [
  ['entries_scheduled', 'Entries scheduled', 'Sessions the schedule tried to open a trade'],
  ['entries_skipped_at_selection', 'Skipped at selection', 'No contract met the delta / volume rules'],
  ['exits_at_a_stale_price', 'Exits at a stale price', 'A leg had no bar that day: filled at its last trade or model mark'],
  ['position_days_clamped_to_spread_width', 'Spread marks clamped', 'Leg closes implied a spread worth more than its width'],
  ['settled_at_expiration', 'Settled at expiration', 'Held to expiry and settled at intrinsic'],
  ['max_abs_delta_miss', 'Max |Δ| miss', 'Largest gap between target and picked delta'],
  ['open_leg_stale_days_at_end', 'Stale days at end', 'Days an open leg had no fresh price at the end'],
]

export function DataTab({ run }: { run: Run }) {
  const dq = run.data_quality
  return (
    <div className="flex flex-col gap-4">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {DQ.map(([k, label, hint]) => {
          const v = dq[k]
          const shown = typeof v === 'number' ? (k === 'max_abs_delta_miss' ? num(v, 3) : int(v)) : '—'
          const warn = typeof v === 'number' && v > 0 && k !== 'entries_scheduled' && k !== 'max_abs_delta_miss' && k !== 'settled_at_expiration'
          return (
            <div key={k} title={hint}>
              <Tile label={label} value={<span className={warn ? 'text-warn' : ''}>{shown}</span>} sub={hint} wrapSub className="h-full" />
            </div>
          )
        })}
        <Tile label="Lake snapshot" value={String(dq.lake_snapshot ?? run.lake_snapshot)} sub="Read-only, queried in place" wrapSub />
      </div>

      <RulesAndEvents run={run} />
      <p className="text-xs leading-relaxed text-faint">
        No look-ahead: contracts are chosen from that session’s closing bars and fill at the same close. Delta is
        Black-Scholes from the close (the lake holds no historical greeks). Positions alive on expiration day settle
        at intrinsic against the raw close.
      </p>
    </div>
  )
}

/** The event summary (with the full log behind a toggle) next to the rules in words. */
export function RulesAndEvents({ run }: { run: BaseRun }) {
  const [showAll, setShowAll] = useState(false)
  const events = run.events.filter((e) => e.type !== 'entry')
  return (
      <div className="grid gap-4 xl:grid-cols-2">
        <Card>
          <CardHeader title="Guard rail and data events" sub="Everything other than routine entries" />
          {run.event_summary.length === 0 ? (
            <p className="px-4 pb-4 text-sm text-muted">No guard rail or data events: every scheduled entry went through.</p>
          ) : (
            <div className="overflow-x-auto px-4 pb-4">
              <table className="w-full text-sm">
                <thead>
                  <tr className="text-left text-xs text-faint">
                    <th className="py-1.5 font-medium">Type</th>
                    <th className="py-1.5 font-medium">Detail</th>
                    <th className="py-1.5 text-right font-medium">Count</th>
                  </tr>
                </thead>
                <tbody>
                  {run.event_summary.map((e, i) => (
                    <tr key={i} className="border-t border-line align-top">
                      <td className="py-2 pr-3 whitespace-nowrap text-fg">{e.type}</td>
                      <td className="py-2 pr-3 text-muted">{e.detail}</td>
                      <td className="py-2 text-right tabular-nums">{e.count}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {events.length > 0 && (
            <div className="border-t border-line px-4 py-2">
              <button type="button" onClick={() => setShowAll(!showAll)} className="min-h-9 text-xs text-accent">
                {showAll ? 'Hide' : 'Show'} event log ({events.length})
              </button>
              {showAll && (
                <div className="mt-2 max-h-80 overflow-auto">
                  <table className="w-full text-xs">
                    <tbody>
                      {events.map((e, i) => (
                        <tr key={i} className="border-t border-line align-top">
                          <td className="py-1.5 pr-3 whitespace-nowrap text-muted tabular-nums">{e.date}</td>
                          <td className="py-1.5 pr-3 whitespace-nowrap text-fg">{e.type}</td>
                          <td className="py-1.5 text-muted">{e.detail}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}
        </Card>

        <Card>
          <CardHeader title="Rules" sub="What this run did, in words" />
          <dl className="px-4 pb-4">
            {run.rules.map((r) => (
              <div key={r.rule} className="grid grid-cols-1 gap-0.5 border-t border-line py-2 first:border-t-0 sm:grid-cols-[8rem_minmax(0,1fr)] sm:gap-3">
                <dt className="text-xs font-medium text-faint sm:pt-0.5">{r.rule}</dt>
                <dd className="text-sm text-fg">{r.setting}</dd>
              </div>
            ))}
          </dl>
        </Card>
      </div>
  )
}

/* ----------------------------------------------------------------------------------------- export */

export function download(name: string, text: string, type: string) {
  const url = URL.createObjectURL(new Blob([text], { type }))
  const a = document.createElement('a')
  a.href = url
  a.download = name
  a.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export function ExportTab({ run }: { run: Run }) {
  const [copied, setCopied] = useState(false)
  const base = runSlug(run)
  return (
    <Card>
      <CardHeader title="Export" sub={`Run ${run.id} · saved on the server under results/webapp/`} />
      <div className="grid gap-2 px-4 pb-4 sm:grid-cols-3">
        <a
          href={api.tradesCsvUrl(run.id)}
          download={`${base}-trades.csv`}
          className="inline-flex min-h-11 items-center justify-center gap-2 rounded-lg border border-line bg-raised px-3 text-sm text-fg hover:bg-line"
        >
          <Icon name="download" /> Trades CSV
          <span className="text-xs text-faint">{run.trades.length} rows</span>
        </a>
        <Button className="min-h-11" onClick={() => download(`${base}.json`, JSON.stringify(run, null, 2), 'application/json')}>
          <Icon name="download" /> Run JSON
          <span className="text-xs text-faint">{money(run.stats.final_equity)}</span>
        </Button>
        <Button
          className="min-h-11"
          onClick={() => {
            void navigator.clipboard?.writeText(JSON.stringify(run.config, null, 2)).then(() => {
              setCopied(true)
              setTimeout(() => setCopied(false), 1500)
            })
          }}
        >
          <Icon name={copied ? 'check' : 'download'} /> {copied ? 'Copied' : 'Copy config JSON'}
        </Button>
      </div>
    </Card>
  )
}
