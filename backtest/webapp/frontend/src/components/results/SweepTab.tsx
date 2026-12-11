import { useEffect, useMemo, useState } from 'react'
import { useStore } from '../../store'
import { decimals, FIELDS, fmtField, type FieldSpec } from '../../lib/fields'
import { int, num, pct, signClass, spct } from '../../lib/format'
import type { ConfigKey, Config, Run } from '../../types'
import { axisStyle, baseOption, EChart, useIsPhone, usePalette, type ChartOption } from '../EChart'
import { Banner, Button, Card, CardHeader, cx, Icon, NumberInput, Select, Spinner } from '../ui'
import { useTweak } from '../../tweakStore' // tweak loop: "Sweep this" seeds the param and range

export const MAX_VALUES = 25

export const SWEEP_LABELS: Record<string, string> = {
  put_delta: 'Put |Δ|',
  call_delta: 'Call Δ',
  take_profit_pct: 'Take profit %',
  stop_loss_pct: 'Stop loss %',
  target_dte: 'Target DTE',
  bp_pct: 'Buying power %',
  wing_width: 'Wing width $',
  risk_pct: 'Risk %',
  exit_at_dte: 'Close at DTE',
  vix_min: 'Min VIX',
  iv_rank_min: 'Min IV rank',
  min_strike_vs_basis: 'Strike vs cost basis',
}

/** Sweepable overlay fields that mean nothing for a covered call (sized by shares, one call leg), and vice versa. */
export const COVERED_ONLY_SWEEP = ['min_strike_vs_basis']
export const NOT_COVERED_SWEEP = ['put_delta', 'wing_width', 'bp_pct', 'risk_pct']

function specFor(param: string, step: number): FieldSpec {
  const f = FIELDS[param as ConfigKey]
  return {
    label: SWEEP_LABELS[param] ?? param,
    short: param,
    min: -1e9,
    max: 1e9,
    step,
    scale: f?.scale,
    suffix: f?.suffix,
    prefix: f?.prefix,
    int: f?.int,
  }
}

export function makeValues(from: number, to: number, step: number, isInt: boolean): number[] {
  if (!(step > 0) || to < from) return []
  const d = Math.max(decimals(step), decimals(from)) + 2
  const out: number[] = []
  for (let i = 0; i <= 1000; i++) {
    const v = Number((from + i * step).toFixed(d))
    if (v > to + step * 1e-6) break
    out.push(isInt ? Math.round(v) : v)
  }
  return [...new Set(out)]
}

export function applySweepValue(param: string, value: number, patch: (p: Partial<Config>) => void, c: Config) {
  const p: Partial<Config> = { [param]: value } as Partial<Config>
  if (param === 'target_dte') {
    p.dte_min = Math.min(c.dte_min, value)
    p.dte_max = Math.max(c.dte_max, value)
  }
  if (param === 'exit_at_dte') p.exit_sessions_before_expiry = 0
  patch(p)
}

export function SweepTab({ run }: { run: Run }) {
  const meta = useStore((s) => s.meta)!
  const sweep = useStore((s) => s.sweep)
  const sweepRunning = useStore((s) => s.sweepRunning)
  const sweepError = useStore((s) => s.sweepError)
  const runSweep = useStore((s) => s.runSweep)
  const config = useStore((s) => s.config)!
  const patch = useStore((s) => s.patch)
  const params = Object.keys(meta.sweepable).filter((p) => !COVERED_ONLY_SWEEP.includes(p))
  const seed = useTweak((s) => (s.sweepSeed?.mode === 'options' ? s.sweepSeed : null))
  const [param, setParam] = useState(seed?.param ?? sweep?.param ?? params[0])
  const [range, setRange] = useState<[number, number, number]>(meta.sweepable[param] ?? [0, 1, 0.1])
  const [applied, setApplied] = useState<number | null>(null)

  useEffect(() => {
    if (seed) setParam(seed.param)
  }, [seed])
  useEffect(() => {
    if (seed?.param === param) setRange(seed.range)
    else if (meta.sweepable[param]) setRange(meta.sweepable[param])
  }, [param, meta, seed])

  const isInt = !!FIELDS[param as ConfigKey]?.int
  const values = useMemo(() => makeValues(range[0], range[1], range[2], isInt), [range, isInt])
  const tooMany = values.length > MAX_VALUES
  const spec = specFor(param, range[2] || 0.01)
  const label = SWEEP_LABELS[param] ?? param
  const shown = sweep
  const fmtV = (v: number) => fmtField(shown?.param ?? param, v)
  const current = shown ? (config[shown.param as ConfigKey] as number | null) : null

  const apply = (v: number) => {
    if (!shown) return
    applySweepValue(shown.param, v, patch, config)
    setApplied(v)
    setTimeout(() => setApplied(null), 2500)
  }

  return (
    <div className="flex flex-col gap-4">
      <Card>
        <CardHeader
          title="Parameter sweep"
          sub={`Re-runs this run’s settings once per value (not saved). Picking the best row is in-sample fitting: confirm it on a later period.`}
        />
        <div className="grid grid-cols-3 gap-3 px-4 pb-4 sm:grid-cols-[minmax(0,1.4fr)_repeat(3,minmax(0,1fr))_auto] sm:items-end">
          <label className="col-span-3 block sm:col-span-1">
            <span className="mb-1 block text-xs text-faint">Parameter</span>
            <Select
              label="Parameter"
              value={param}
              onChange={setParam}
              options={params.map((p) => ({ value: p, label: SWEEP_LABELS[p] ?? p }))}
            />
          </label>
          {(['From', 'To', 'Step'] as const).map((l, i) => (
            <label key={l} className="block">
              <span className="mb-1 block text-xs text-faint">{l}</span>
              <NumberInput
                value={range[i]}
                onChange={(v) => {
                  const r = [...range] as [number, number, number]
                  r[i] = v
                  setRange(r)
                }}
                spec={i === 2 ? { ...spec, hardMin: 1e-6 } : spec}
                ariaLabel={`${label} ${l.toLowerCase()}`}
                width="w-full"
              />
            </label>
          ))}
          <Button
            variant="primary"
            className="col-span-3 min-h-10 sm:col-span-1"
            disabled={sweepRunning || tooMany || values.length === 0}
            onClick={() => runSweep(param, values)}
          >
            {sweepRunning ? <Spinner /> : <Icon name="play" />}
            {sweepRunning ? 'Sweeping…' : `Run ${values.length} backtests`}
          </Button>
        </div>
        <div className="flex flex-wrap gap-1 px-4 pb-4 text-[11px] text-faint">
          {values.slice(0, MAX_VALUES).map((v) => (
            <span key={v} className="rounded bg-raised px-1.5 py-0.5 tabular-nums">
              {fmtField(param, v)}
            </span>
          ))}
          {tooMany && <span className="text-neg">… {values.length} values: at most {MAX_VALUES}. Widen the step.</span>}
        </div>
        {sweepRunning && <div className="indeterminate mx-4 mb-4 h-1 rounded-full bg-raised text-accent" />}
      </Card>

      {sweepError && <Banner tone="error">{sweepError}</Banner>}

      {shown && shown.rows.length > 0 && (
        <>
          <Card>
            <CardHeader
              title={`CAGR and max drawdown vs ${SWEEP_LABELS[shown.param] ?? shown.param}`}
              sub="Click a point or a row to use that value in the builder"
            />
            <SweepChart rows={shown.rows} param={shown.param} onPick={apply} />
          </Card>
          {applied !== null && (
            <div className="fade-in">
              <Banner tone="info">
                Applied {SWEEP_LABELS[shown.param] ?? shown.param} = {fmtV(applied)} to the builder. Run again to see it.
              </Banner>
            </div>
          )}
          <Card className="overflow-hidden">
            <div className="overflow-x-auto">
              <table className="w-full text-sm tabular-nums">
                <thead>
                  <tr className="border-b border-line text-xs text-faint">
                    {[SWEEP_LABELS[shown.param] ?? shown.param, 'Return', 'CAGR', 'Max DD', 'Sharpe', 'Win rate', 'Trades', 'Max BP'].map(
                      (h, i) => (
                        <th key={h} className={cx('px-3 py-2 font-medium whitespace-nowrap first:pl-4', i > 0 && 'text-right', i === 0 && 'text-left')}>
                          {h}
                        </th>
                      ),
                    )}
                    <th className="w-10" />
                  </tr>
                </thead>
                <tbody>
                  {shown.rows.map((r) => {
                    const isCur = current !== null && Math.abs((current ?? NaN) - r.value) < 1e-9
                    return (
                      <tr
                        key={r.value}
                        onClick={() => apply(r.value)}
                        className={cx('group cursor-pointer border-b border-line last:border-0 hover:bg-panel-2', isCur && 'bg-accent-soft')}
                      >
                        <td className="px-3 py-2 pl-4 font-medium whitespace-nowrap text-fg">
                          {fmtV(r.value)}
                          {isCur && <span className="ml-2 text-[10px] font-normal text-accent">builder</span>}
                        </td>
                        <td className={cx('px-3 py-2 text-right', signClass(r.total_return))}>{spct(r.total_return)}</td>
                        <td className={cx('px-3 py-2 text-right', signClass(r.cagr))}>{spct(r.cagr)}</td>
                        <td className="px-3 py-2 text-right text-neg">{pct(r.max_drawdown)}</td>
                        <td className="px-3 py-2 text-right">{num(r.sharpe)}</td>
                        <td className="px-3 py-2 text-right">{pct(r.win_rate, 0)}</td>
                        <td className="px-3 py-2 text-right">{int(r.trades)}</td>
                        <td className="px-3 py-2 text-right">{pct(r.max_bp_util, 0)}</td>
                        <td className="px-2 text-right text-xs text-accent opacity-0 group-hover:opacity-100">Use</td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          </Card>
        </>
      )}
      {!shown && !sweepRunning && (
        <p className="text-center text-xs text-faint">Sweeps run around the displayed run ({run.label}).</p>
      )}
    </div>
  )
}

export function SweepChart({
  rows,
  param,
  onPick,
  fmt,
}: {
  rows: { value: number; cagr: number | null; max_drawdown: number | null; sharpe: number | null }[]
  param: string
  onPick: (v: number) => void
  fmt?: (v: number) => string
}) {
  const pal = usePalette()
  const phone = useIsPhone()
  const option = useMemo<ChartOption>(() => {
    const b = baseOption(pal, phone)
    return {
      ...b,
      tooltip: { ...b.tooltip, valueFormatter: (v: number) => spct(v) },
      legend: { ...b.legend, data: ['CAGR', 'Max drawdown'] },
      xAxis: { type: 'category', data: rows.map((r) => (fmt ? fmt(r.value) : fmtField(param, r.value))), ...axisStyle(pal), splitLine: { show: false } },
      yAxis: { type: 'value', ...axisStyle(pal, phone), axisLabel: { color: pal.faint, formatter: (v: number) => pct(v, 0) } },
      series: [
        {
          name: 'CAGR',
          type: 'line',
          data: rows.map((r) => r.cagr),
          symbolSize: 7,
          lineStyle: { width: 2, color: pal.accent },
          itemStyle: { color: pal.accent },
          markLine: { symbol: 'none', silent: true, data: [{ yAxis: 0 }], lineStyle: { color: pal.faint, type: 'solid', width: 0.8 }, label: { show: false } },
        },
        {
          name: 'Max drawdown',
          type: 'line',
          data: rows.map((r) => r.max_drawdown),
          symbolSize: 7,
          lineStyle: { width: 2, color: pal.neg },
          itemStyle: { color: pal.neg },
          areaStyle: { color: pal.neg, opacity: 0.08 },
        },
      ],
    }
  }, [rows, pal, phone, param, fmt])
  return (
    <div className="px-2 pb-3">
      <EChart option={option} height={phone ? 220 : 280} onClick={(p) => onPick(rows[p.dataIndex].value)} />
    </div>
  )
}
