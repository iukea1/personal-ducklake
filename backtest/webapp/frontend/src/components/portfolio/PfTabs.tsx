import { useEffect, useMemo, useState } from 'react'
import { api } from '../../api'
import { useStore } from '../../store'
import { FIELDS, fmtField, type FieldSpec } from '../../lib/fields'
import { int, kmoney, money, num, pct, shortDate, signClass, smoney, spct } from '../../lib/format'
import { fmtPf, PF_FIELDS, PF_SWEEPABLE, runSlug } from '../../lib/portfolio'
import type { Config, ConfigKey, PfKey, PfRun, RebalanceRow } from '../../types'
import { esc } from '../anatomy/kit'
import { axisStyle, baseOption, EChart, useIsPhone, usePalette, type ChartOption } from '../EChart'
import { download } from '../results/OtherTabs'
import { applySweepValue, COVERED_ONLY_SWEEP, makeValues, MAX_VALUES, NOT_COVERED_SWEEP, SWEEP_LABELS, SweepChart } from '../results/SweepTab'
import { useTweak } from '../../tweakStore' // tweak loop: "Sweep this" seeds the param and range
import { Banner, Button, Card, CardHeader, Chip, cx, Icon, NumberInput, Select, Spinner, Tile } from '../ui'

function dateAxis(pal: ReturnType<typeof usePalette>, data: string[]) {
  return {
    type: 'category',
    data,
    boundaryGap: false,
    ...axisStyle(pal),
    splitLine: { show: false },
    axisLabel: { color: pal.faint, hideOverlap: true, formatter: (v: string) => shortDate(v) },
  }
}

/* ----------------------------------------------------------------------------------------- allocation */

export function AllocationTab({ run }: { run: PfRun }) {
  const pal = usePalette()
  const phone = useIsPhone()
  const hs = run.holdings_series
  const syms = Object.keys(hs.weights).filter((k) => k !== 'cash' && k !== 'options')
  const extra = ['options', 'cash'].filter((k) => k in hs.weights)
  const nameOf = (k: string) => (k === 'cash' ? 'Cash / loan' : k === 'options' ? 'Options (net)' : k)
  const colorOf = (k: string, i: number) => (k === 'cash' ? pal.bench : k === 'options' ? pal.warn : pal.series[i % pal.series.length])
  const target = new Map(run.config.portfolio.holdings.map((h) => [h.symbol, h.weight]))
  const option = useMemo<ChartOption>(() => {
    const b = baseOption(pal, phone)
    // rounding noise (±0.1%) would flicker between the stacks above and below zero
    const clean = (a: (number | null)[], f: (v: number) => number) =>
      a.map((v) => (v === null ? null : Math.abs(v) < 0.002 ? 0 : f(v)))
    type S = { name: string; data: (number | null)[]; color: string; stack: 'pos' | 'neg'; opacity: number }
    const list: S[] = syms.map((k, i) => ({
      name: k, data: clean(hs.weights[k], (v) => v), color: colorOf(k, i), stack: 'pos', opacity: 0.75,
    }))
    const split = (k: string, posName: string, negName: string, opacity: number) => {
      if (!(k in hs.weights)) return
      const pos = clean(hs.weights[k], (v) => Math.max(v, 0))
      const neg = clean(hs.weights[k], (v) => Math.min(v, 0))
      const c = colorOf(k, 0)
      if (pos.some((v) => v)) list.push({ name: posName, data: pos, color: c, stack: 'pos', opacity })
      if (neg.some((v) => v)) list.push({ name: negName, data: neg, color: k === 'cash' ? pal.neg : c, stack: 'neg', opacity })
    }
    split('options', 'Options', 'Short options', 0.5)
    split('cash', 'Cash', 'Margin loan', 0.35)
    return {
      ...b,
      grid: { ...b.grid, top: phone ? 8 + 20 * Math.ceil(list.length / 3) : 36 },
      tooltip: {
        ...b.tooltip,
        valueFormatter: (v: number) => pct(v, 1),
      },
      legend: { ...b.legend, type: 'scroll', left: 0, right: 0, data: list.map((s) => s.name) },
      xAxis: dateAxis(pal, hs.date),
      yAxis: {
        type: 'value',
        min: (v: { min: number }) => (v.min < 0 ? Math.floor(v.min * 10) / 10 : 0),
        max: (v: { max: number }) => Math.max(1, Math.ceil(v.max * 10 - 0.05) / 10),
        ...axisStyle(pal, phone),
        axisLabel: { color: pal.faint, formatter: (v: number) => pct(v, 0) },
      },
      dataZoom: [{ type: 'inside' }],
      series: list.map((s) => ({
        name: s.name,
        type: 'line',
        stack: s.stack,
        data: s.data,
        showSymbol: false,
        lineStyle: { width: 0.8, color: s.color },
        itemStyle: { color: s.color },
        areaStyle: { color: s.color, opacity: s.opacity },
        emphasis: { focus: 'series' },
      })),
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hs, pal, phone])
  const last = (k: string) => {
    const a = hs.weights[k]
    for (let i = a.length - 1; i >= 0; i--) if (a[i] !== null) return a[i] as number
    return null
  }
  return (
    <div className="flex flex-col gap-4">
      <Card>
        <CardHeader
          title="Weights over time"
          sub="Share of equity per holding, sampled weekly. Below zero: the margin loan and short options, which equity also pays for."
        />
        <div className="px-2 pb-3">
          <EChart option={option} height={phone ? 260 : 340} />
        </div>
      </Card>
      <Card>
        <CardHeader title="Target vs end" sub="Where the weights finished against their targets" />
        <div className="overflow-x-auto px-4 pb-4">
          <table className="w-full text-sm tabular-nums">
            <thead>
              <tr className="text-left text-xs text-faint">
                <th className="py-1.5 font-medium">Holding</th>
                <th className="py-1.5 text-right font-medium">Target</th>
                <th className="py-1.5 text-right font-medium">End</th>
                <th className="py-1.5 text-right font-medium">Drift</th>
              </tr>
            </thead>
            <tbody>
              {[...syms, ...extra].map((k, i) => {
                const lev = run.config.portfolio.leverage
                const t =
                  k === 'options' ? null : k === 'cash' ? 1 - lev * run.config.portfolio.holdings.reduce((a, h) => a + h.weight, 0) : (target.get(k) ?? 0) * lev
                const e = last(k)
                const d = e === null || t === null ? null : e - t
                return (
                  <tr key={k} className="border-t border-line">
                    <td className="py-2">
                      <span className="mr-2 inline-block size-2.5 rounded-sm align-middle" style={{ background: colorOf(k, i) }} />
                      <span className="font-medium text-fg">{nameOf(k)}</span>
                    </td>
                    <td className="py-2 text-right text-muted">{pct(t, 1)}</td>
                    <td className="py-2 text-right text-fg">{pct(e, 1)}</td>
                    <td className={cx('py-2 text-right', Math.abs(d ?? 0) > 0.05 ? 'text-warn' : 'text-muted')}>{t === null ? '—' : spct(d, 1)}</td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  )
}

/* ----------------------------------------------------------------------------------------- attribution */

const ATTR: [keyof PfRun['attribution'], string, string][] = [
  ['equity_sleeve', 'Equity sleeve', 'Price moves of the holdings (and dividends, when reinvested)'],
  ['dividends', 'Cash dividends', 'Dividends paid out to cash or the money market (not reinvested)'],
  ['options', 'Options', 'Overlay P&L before fees'],
  ['interest', 'Interest', 'Earned on cash minus paid on the loan'],
  ['money_market_interest', 'Money market', 'T-bill interest on swept premium and dividends'],
  ['stock_costs', 'Stock costs', 'cost_bps on every stock trade'],
  ['option_fees', 'Option fees', 'Overlay fees, commission and slippage'],
]

export function AttributionTab({ run }: { run: PfRun }) {
  const pal = usePalette()
  const phone = useIsPhone()
  const a = run.attribution
  // the cash-dividend and money-market rows only show when they carry something (older runs lack them)
  const rows = ATTR.filter(([k]) => (k !== 'dividends' && k !== 'money_market_interest') || (a[k] ?? 0) !== 0)
  const total = rows.reduce((s, [k]) => s + (a[k] ?? 0), 0)
  const actual = (run.stats.final_equity ?? NaN) - run.config.portfolio.capital
  const gap = Number.isFinite(actual) ? total - actual : 0
  const option = useMemo<ChartOption>(() => {
    const b = baseOption(pal, phone)
    let cum = 0
    const base: number[] = []
    const len: { value: number; itemStyle: { color: string; borderRadius: number } }[] = []
    for (const [k] of rows) {
      const v = a[k] ?? 0
      const lo = Math.min(cum, cum + v)
      base.push(lo)
      len.push({ value: Math.abs(v), itemStyle: { color: v >= 0 ? pal.pos : pal.neg, borderRadius: 3 } })
      cum += v
    }
    base.push(Math.min(0, total))
    len.push({ value: Math.abs(total), itemStyle: { color: pal.accent, borderRadius: 3 } })
    const cats = [...rows.map(([, l]) => l), 'Total P&L']
    const vals = [...rows.map(([k]) => a[k] ?? 0), total]
    return {
      ...b,
      grid: { ...b.grid, top: 8, right: phone ? 12 : 64 },
      tooltip: {
        ...b.tooltip,
        trigger: 'axis',
        axisPointer: { type: 'shadow' },
        formatter: (ps: { dataIndex: number }[]) => {
          const i = ps[0].dataIndex
          return `${cats[i]}: <b style="color:${vals[i] >= 0 ? pal.pos : pal.neg}">${smoney(vals[i])}</b>`
        },
      },
      xAxis: { type: 'value', ...axisStyle(pal, phone), axisLabel: { color: pal.faint, formatter: kmoney } },
      yAxis: {
        type: 'category',
        data: cats,
        inverse: true,
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: { color: pal.muted, fontSize: phone ? 10 : 12 },
      },
      series: [
        { type: 'bar', stack: 'w', stackStrategy: 'all', data: base, itemStyle: { color: 'transparent' }, silent: true, barWidth: '58%' },
        {
          type: 'bar',
          stack: 'w',
          stackStrategy: 'all',
          data: len,
          label: {
            show: !phone,
            position: 'right',
            color: pal.muted,
            formatter: (p: { dataIndex: number }) => smoney(vals[p.dataIndex]),
          },
        },
      ],
    }
  }, [a, rows, pal, phone, total])
  return (
    <div className="flex flex-col gap-4">
      <Card>
        <CardHeader title="Where the P&L came from" sub={`From ${kmoney(run.config.portfolio.capital)} to ${money(run.stats.final_equity)}`} />
        <div className="px-2 pb-3">
          <EChart option={option} height={phone ? 240 : 280} />
        </div>
      </Card>
      <Card>
        <div className="overflow-x-auto px-4 py-3">
          <table className="w-full text-sm tabular-nums">
            <thead>
              <tr className="text-left text-xs text-faint">
                <th className="py-1.5 font-medium">Component</th>
                <th className="py-1.5 text-right font-medium">P&amp;L</th>
                <th className="py-1.5 text-right font-medium">% of capital</th>
                <th className="hidden py-1.5 pl-4 font-medium sm:table-cell">What it is</th>
              </tr>
            </thead>
            <tbody>
              {rows.map(([k, label, hint]) => (
                <tr key={k} className="border-t border-line">
                  <td className="py-2 text-fg">{label}</td>
                  <td className={cx('py-2 text-right font-medium', signClass(a[k]))}>{smoney(a[k])}</td>
                  <td className={cx('py-2 text-right', signClass(a[k]))}>{spct((a[k] ?? 0) / run.config.portfolio.capital)}</td>
                  <td className="hidden py-2 pl-4 text-xs text-muted sm:table-cell">{hint}</td>
                </tr>
              ))}
              <tr className="border-t border-line-strong">
                <td className="py-2 font-semibold text-fg">Total</td>
                <td className={cx('py-2 text-right font-semibold', signClass(total))}>{smoney(total)}</td>
                <td className={cx('py-2 text-right font-semibold', signClass(total))}>{spct(total / run.config.portfolio.capital)}</td>
                <td className="hidden py-2 pl-4 text-xs text-muted sm:table-cell">= final equity − capital</td>
              </tr>
            </tbody>
          </table>
          {Math.abs(gap) > 1 && (
            <p className="mt-2 text-xs text-warn">
              The components sum to {money(total)}, {money(Math.abs(gap))} {gap > 0 ? 'more' : 'less'} than final equity − capital ({money(actual)}).
            </p>
          )}
        </div>
      </Card>
    </div>
  )
}

/* ----------------------------------------------------------------------------------------- financing */

export function FinancingTab({ run }: { run: PfRun }) {
  const pal = usePalette()
  const phone = useIsPhone()
  const s = run.series
  const st = run.stats
  const group = `fin-${run.id}`
  const { loan, req, cum } = useMemo(() => {
    const b = baseOption(pal, phone)
    const x = dateAxis(pal, s.date)
    const loan: ChartOption = {
      ...b,
      grid: { ...b.grid, right: phone ? 8 : 16 },
      tooltip: {
        ...b.tooltip,
        formatter: (ps: { seriesName: string; value: number; axisValue: string; color: string }[]) =>
          `<div style="font-weight:600">${shortDate(ps[0]?.axisValue)}</div>` +
          ps.map((p) => `<div>${esc(p.seriesName)}: <b>${p.seriesName === 'Gross leverage' ? `${num(p.value)}×` : money(p.value)}</b></div>`).join(''),
      },
      legend: { ...b.legend, data: ['Margin loan', 'Gross leverage'] },
      xAxis: x,
      yAxis: [
        { type: 'value', min: 0, ...axisStyle(pal, phone), axisLabel: { color: pal.faint, formatter: kmoney } },
        {
          type: 'value',
          min: 0,
          max: (v: { max: number }) => Math.max(1.2, Math.ceil(v.max * 10) / 10),
          ...axisStyle(pal, phone),
          splitLine: { show: false },
          axisLabel: { color: pal.faint, formatter: (v: number) => `${num(v, 1)}×` },
        },
      ],
      dataZoom: [{ type: 'inside' }],
      series: [
        {
          name: 'Margin loan',
          type: 'line',
          data: s.loan,
          showSymbol: false,
          step: 'end',
          lineStyle: { width: 1.2, color: pal.warn },
          itemStyle: { color: pal.warn },
          areaStyle: { color: pal.warn, opacity: 0.15 },
        },
        {
          name: 'Gross leverage',
          type: 'line',
          yAxisIndex: 1,
          data: s.gross_leverage,
          showSymbol: false,
          lineStyle: { width: 1.6, color: pal.accent },
          itemStyle: { color: pal.accent },
          markLine: {
            symbol: 'none',
            silent: true,
            data: [{ yAxis: 1, lineStyle: { color: pal.faint, type: 'dashed' }, label: { formatter: '1.0×', color: pal.faint, position: 'insideStartTop', fontSize: 10 } }],
          },
        },
      ],
    }
    const req: ChartOption = {
      ...b,
      tooltip: { ...b.tooltip, valueFormatter: (v: number) => money(v) },
      legend: { ...b.legend, data: ['Equity', 'Requirement', 'Stock value'] },
      xAxis: x,
      yAxis: { type: 'value', ...axisStyle(pal, phone), axisLabel: { color: pal.faint, formatter: kmoney } },
      dataZoom: [{ type: 'inside' }],
      series: [
        { name: 'Equity', type: 'line', data: s.equity, showSymbol: false, lineStyle: { width: 1.8, color: pal.accent }, itemStyle: { color: pal.accent } },
        { name: 'Stock value', type: 'line', data: s.stock_value, showSymbol: false, lineStyle: { width: 1.1, color: pal.bench, type: 'dashed' }, itemStyle: { color: pal.bench } },
        {
          name: 'Requirement',
          type: 'line',
          data: s.margin,
          showSymbol: false,
          step: 'end',
          lineStyle: { width: 1.2, color: pal.neg },
          itemStyle: { color: pal.neg },
          areaStyle: { color: pal.neg, opacity: 0.1 },
        },
      ],
    }
    const cum: ChartOption = {
      ...b,
      tooltip: { ...b.tooltip, valueFormatter: (v: number) => smoney(v) },
      legend: { ...b.legend, data: ['Net interest', ...(run.config.options ? ['Options P&L'] : [])] },
      xAxis: x,
      yAxis: { type: 'value', ...axisStyle(pal, phone), axisLabel: { color: pal.faint, formatter: kmoney } },
      dataZoom: [{ type: 'inside' }],
      series: [
        {
          name: 'Net interest',
          type: 'line',
          data: s.interest_cum,
          showSymbol: false,
          lineStyle: { width: 1.6, color: pal.series[2] },
          itemStyle: { color: pal.series[2] },
          markLine: { symbol: 'none', silent: true, data: [{ yAxis: 0 }], lineStyle: { color: pal.faint, type: 'solid', width: 0.8 }, label: { show: false } },
        },
        ...(run.config.options
          ? [{ name: 'Options P&L', type: 'line', data: s.options_pnl_cum, showSymbol: false, lineStyle: { width: 1.6, color: pal.series[3] }, itemStyle: { color: pal.series[3] } }]
          : []),
      ],
    }
    return { loan, req, cum }
  }, [s, pal, phone, run.config.options])
  const mc = st.margin_calls ?? 0
  return (
    <div className="flex flex-col gap-4">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 xl:grid-cols-6">
        <Tile label="Interest earned" value={money(st.interest_earned)} tone={(st.interest_earned ?? 0) > 0 ? 'pos' : ''} sub="cash at T-bills" />
        <Tile label="Interest paid" value={money(st.interest_paid)} tone={(st.interest_paid ?? 0) > 0 ? 'neg' : ''} sub={`T-bill + ${pct(run.config.portfolio.margin_spread, 2)}`} />
        <Tile label="Max loan" value={money(st.max_loan)} sub={`${pct((st.max_loan ?? 0) / run.config.portfolio.capital, 0)} of capital`} />
        <Tile label="Avg leverage" value={`${num(st.avg_gross_leverage)}×`} sub={`gross · max ${num(st.max_gross_leverage)}×`} />
        <Tile label="Margin calls" value={<span className={mc ? 'text-neg' : ''}>{int(mc)}</span>} sub={run.config.portfolio.margin_call === 'liquidate' ? 'liquidated' : 'flagged only'} />
        <Tile label="Turnover" value={`${pct(st.turnover, 0)}/yr`} sub={`${int(st.rebalance_count)} rebalances`} />
      </div>
      <Card>
        <CardHeader title="Margin loan and gross leverage" sub="Loan = negative cash. Gross leverage = stock value / equity." />
        <div className="px-2 pb-3">
          <EChart option={loan} height={phone ? 220 : 280} group={group} />
        </div>
      </Card>
      <div className="grid gap-4 xl:grid-cols-2">
        <Card>
          <CardHeader title="Requirement vs equity" sub="Maintenance requirement of stock and options: a margin call when it crosses equity" />
          <div className="px-2 pb-3">
            <EChart option={req} height={phone ? 220 : 260} group={group} />
          </div>
        </Card>
        <Card>
          <CardHeader title="Cumulative interest and options P&L" sub="+ = earned" />
          <div className="px-2 pb-3">
            <EChart option={cum} height={phone ? 220 : 260} group={group} />
          </div>
        </Card>
      </div>
    </div>
  )
}

/* ----------------------------------------------------------------------------------------- rebalances */

const PAGE = 100

export function RebalancesTab({ run }: { run: PfRun }) {
  const phone = useIsPhone()
  const [reasons, setReasons] = useState<string[]>([])
  const [limit, setLimit] = useState(PAGE)
  const all = useMemo(() => [...new Set(run.rebalances.map((r) => r.reason))], [run])
  const rows = useMemo(
    () => run.rebalances.filter((r) => reasons.length === 0 || reasons.includes(r.reason)),
    [run, reasons],
  )
  const traded = rows.reduce((a, r) => a + Math.abs(r.value), 0)
  const cost = rows.reduce((a, r) => a + r.cost, 0)
  if (!run.rebalances.length) return <Card className="p-6 text-center text-sm text-muted">No stock trades in this run.</Card>
  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
        <div className="-mx-3 flex gap-1.5 overflow-x-auto px-3 no-scrollbar sm:mx-0 sm:flex-wrap sm:px-0">
          {all.map((r) => (
            <Chip key={r} active={reasons.includes(r)} onClick={() => setReasons(reasons.includes(r) ? reasons.filter((x) => x !== r) : [...reasons, r])}>
              {r}
            </Chip>
          ))}
          {reasons.length > 0 && (
            <button type="button" onClick={() => setReasons([])} className="min-h-9 px-2 text-xs text-accent sm:min-h-7">
              Clear
            </button>
          )}
        </div>
        <div className="text-xs text-muted sm:ml-auto sm:shrink-0">
          {rows.length} trade{rows.length === 1 ? '' : 's'} · {money(traded)} traded · {money(cost)} costs
          {run.rebalances.length >= 3000 && <span className="text-warn"> · first 3,000 shown</span>}
        </div>
      </div>
      {phone ? (
        <div className="flex flex-col gap-2">
          {rows.slice(0, limit).map((r, i) => (
            <RebalanceCard key={i} r={r} />
          ))}
        </div>
      ) : (
        <Card className="overflow-hidden">
          <div className="max-h-[640px] overflow-auto">
            <table className="w-full text-sm tabular-nums">
              <thead className="sticky top-0 z-10 bg-panel">
                <tr className="border-b border-line text-xs text-faint">
                  {['Date', 'Symbol', 'Shares Δ', 'Price', 'Value', 'Cost', 'Reason'].map((h, i) => (
                    <th key={h} className={cx('px-2 py-2 font-medium whitespace-nowrap first:pl-4', i >= 2 && i <= 5 ? 'text-right' : 'text-left')}>
                      {h}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {rows.slice(0, limit).map((r, i) => (
                  <tr key={i} className="border-b border-line hover:bg-panel-2">
                    <td className="px-2 py-1.5 pl-4 whitespace-nowrap text-muted">{shortDate(r.date)}</td>
                    <td className="px-2 py-1.5 font-medium text-fg">{r.symbol}</td>
                    <td className={cx('px-2 py-1.5 text-right', signClass(r.shares_delta))}>{fmtShares(r.shares_delta)}</td>
                    <td className="px-2 py-1.5 text-right">{num(r.price)}</td>
                    <td className={cx('px-2 py-1.5 text-right', signClass(r.value))}>{smoney(r.value)}</td>
                    <td className="px-2 py-1.5 text-right text-muted">{money(r.cost, 2)}</td>
                    <td className={cx('px-2 py-1.5', /margin|delist/.test(r.reason) ? 'text-warn' : 'text-muted')}>{r.reason}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}
      {rows.length > limit && (
        <button type="button" onClick={() => setLimit(limit + PAGE * 5)} className="min-h-10 rounded-lg border border-line text-sm text-muted hover:text-fg">
          Show more ({rows.length - limit} hidden)
        </button>
      )}
    </div>
  )
}

function fmtShares(x: number) {
  const s = Math.abs(x) < 10 ? num(x, 3) : num(x, 1)
  return x > 0 ? `+${s}` : s
}

function RebalanceCard({ r }: { r: RebalanceRow }) {
  return (
    <div className="rounded-xl border border-line bg-panel px-3.5 py-2.5">
      <div className="flex items-center justify-between gap-2">
        <span className="text-sm">
          <span className="font-semibold text-fg">{r.symbol}</span>{' '}
          <span className={cx('text-xs', r.shares_delta > 0 ? 'text-pos' : 'text-neg')}>{r.shares_delta > 0 ? 'BUY' : 'SELL'}</span>
        </span>
        <span className={cx('text-sm font-semibold tabular-nums', signClass(r.value))}>{smoney(r.value)}</span>
      </div>
      <div className="flex items-center justify-between gap-2 text-xs text-muted tabular-nums">
        <span>
          {shortDate(r.date)} · {fmtShares(r.shares_delta)} @ {num(r.price)}
        </span>
        <span className={/margin|delist/.test(r.reason) ? 'text-warn' : ''}>{r.reason}</span>
      </div>
    </div>
  )
}

/* ----------------------------------------------------------------------------------------- sweep */

const PF_SWEEP_LABEL: Record<string, string> = {
  leverage: 'Leverage',
  drift_pct: 'Drift band (pts)',
  cost_bps: 'Stock cost (bps)',
  margin_spread: 'Margin loan spread',
}

function paramLabel(p: string) {
  const [scope, f] = p.split('.')
  return scope === 'portfolio' ? `Portfolio · ${PF_SWEEP_LABEL[f] ?? f}` : `Overlay · ${SWEEP_LABELS[f] ?? f}`
}

function fmtParam(p: string, v: number) {
  const [scope, f] = p.split('.')
  return scope === 'portfolio' ? fmtPf(f as PfKey, v) : fmtField(f, v)
}

function specFor(p: string, step: number): FieldSpec {
  const [scope, f] = p.split('.')
  const base = scope === 'portfolio' ? PF_FIELDS[f as PfKey] : FIELDS[f as ConfigKey]
  return { label: paramLabel(p), short: f, min: -1e9, max: 1e9, step, scale: base?.scale, suffix: base?.suffix, prefix: base?.prefix, unit: base?.unit, int: base?.int }
}

export function PfSweepTab({ run }: { run: PfRun }) {
  const meta = useStore((s) => s.meta)!
  const sweep = useStore((s) => s.pfSweep)
  const running = useStore((s) => s.pfSweepRunning)
  const error = useStore((s) => s.pfSweepError)
  const runSweep = useStore((s) => s.runPfSweep)
  const pf = useStore((s) => s.pf)!
  const overlay = useStore((s) => s.overlay)
  const patchPf = useStore((s) => s.patchPf)
  const patchOverlay = useStore((s) => s.patchOverlay)
  const ranges: Record<string, [number, number, number]> = useMemo(() => {
    const r: Record<string, [number, number, number]> = {}
    for (const [k, v] of Object.entries(PF_SWEEPABLE)) r[`portfolio.${k}`] = v
    const covered = !!meta.structures.find((s) => s.name === run.config.options?.structure)?.portfolio_only
    if (run.config.options)
      for (const [k, v] of Object.entries(meta.sweepable))
        if (!(covered ? NOT_COVERED_SWEEP : COVERED_ONLY_SWEEP).includes(k)) r[`options.${k}`] = v
    return r
  }, [meta, run.config.options])
  const params = Object.keys(ranges)
  const seed = useTweak((s) => (s.sweepSeed?.mode === 'portfolio' && ranges[s.sweepSeed.param] ? s.sweepSeed : null))
  const [param, setParam] = useState(seed?.param ?? (sweep?.param && ranges[sweep.param] ? sweep.param : params[0]))
  const [range, setRange] = useState<[number, number, number]>(ranges[param])
  const [applied, setApplied] = useState<number | null>(null)
  useEffect(() => {
    if (seed) setParam(seed.param)
  }, [seed])
  useEffect(() => {
    if (seed?.param === param) setRange(seed.range)
    else if (ranges[param]) setRange(ranges[param])
  }, [param, ranges, seed])
  const isInt = !!specFor(param, 1).int
  const values = useMemo(() => makeValues(range[0], range[1], range[2], isInt), [range, isInt])
  const tooMany = values.length > MAX_VALUES
  const spec = specFor(param, range[2] || 0.01)
  const shown = sweep
  const fmtV = useMemo(() => (v: number) => fmtParam(shown?.param ?? param, v), [shown, param])
  const current = (() => {
    if (!shown) return null
    const [scope, f] = shown.param.split('.')
    const v = scope === 'portfolio' ? pf[f as PfKey] : overlay?.[f as ConfigKey]
    return typeof v === 'number' ? v : null
  })()
  const apply = (v: number) => {
    if (!shown) return
    const [scope, f] = shown.param.split('.')
    if (scope === 'portfolio') patchPf({ [f]: v })
    else if (overlay) applySweepValue(f, v, (p: Partial<Config>) => patchOverlay(p), overlay)
    setApplied(v)
    setTimeout(() => setApplied(null), 2500)
  }
  return (
    <div className="flex flex-col gap-4">
      <Card>
        <CardHeader
          title="Parameter sweep"
          sub="Re-runs this run’s settings once per value (not saved). Picking the best row is in-sample fitting: confirm it on a later period."
        />
        <div className="grid grid-cols-3 gap-3 px-4 pb-4 sm:grid-cols-[minmax(0,1.6fr)_repeat(3,minmax(0,1fr))_auto] sm:items-end">
          <label className="col-span-3 block sm:col-span-1">
            <span className="mb-1 block text-xs text-faint">Parameter</span>
            <Select label="Parameter" value={param} onChange={setParam} options={params.map((p) => ({ value: p, label: paramLabel(p) }))} />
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
                ariaLabel={`${paramLabel(param)} ${l.toLowerCase()}`}
                width="w-full"
              />
            </label>
          ))}
          <Button variant="primary" className="col-span-3 min-h-10 sm:col-span-1" disabled={running || tooMany || values.length === 0} onClick={() => runSweep(param, values)}>
            {running ? <Spinner /> : <Icon name="play" />}
            {running ? 'Sweeping…' : `Run ${values.length} backtests`}
          </Button>
        </div>
        <div className="flex flex-wrap gap-1 px-4 pb-4 text-[11px] text-faint">
          {values.slice(0, MAX_VALUES).map((v) => (
            <span key={v} className="rounded bg-raised px-1.5 py-0.5 tabular-nums">
              {fmtParam(param, v)}
            </span>
          ))}
          {tooMany && <span className="text-neg">… {values.length} values: at most {MAX_VALUES}. Widen the step.</span>}
        </div>
        {running && <div className="indeterminate mx-4 mb-4 h-1 rounded-full bg-raised text-accent" />}
      </Card>
      {error && <Banner tone="error">{error}</Banner>}
      {shown && shown.rows.length > 0 && (
        <>
          <Card>
            <CardHeader title={`CAGR and max drawdown vs ${paramLabel(shown.param)}`} sub="Click a point or a row to use that value in the builder" />
            <SweepChart rows={shown.rows} param={shown.param} onPick={apply} fmt={fmtV} />
          </Card>
          {applied !== null && (
            <div className="fade-in">
              <Banner tone="info">
                Applied {paramLabel(shown.param)} = {fmtV(applied)} to the builder. Run again to see it.
              </Banner>
            </div>
          )}
          <Card className="overflow-hidden">
            <div className="overflow-x-auto">
              <table className="w-full text-sm tabular-nums">
                <thead>
                  <tr className="border-b border-line text-xs text-faint">
                    {['Value', 'Return', 'CAGR', 'Max DD', 'Sharpe', 'Options P&L', 'Max lev.', 'Trades'].map((h, i) => (
                      <th key={h} className={cx('px-3 py-2 font-medium whitespace-nowrap first:pl-4', i > 0 ? 'text-right' : 'text-left')}>
                        {h}
                      </th>
                    ))}
                    <th className="w-10" />
                  </tr>
                </thead>
                <tbody>
                  {shown.rows.map((r) => {
                    const isCur = current !== null && Math.abs(current - r.value) < 1e-9
                    return (
                      <tr key={r.value} onClick={() => apply(r.value)} className={cx('group cursor-pointer border-b border-line last:border-0 hover:bg-panel-2', isCur && 'bg-accent-soft')}>
                        <td className="px-3 py-2 pl-4 font-medium whitespace-nowrap text-fg">
                          {fmtV(r.value)}
                          {isCur && <span className="ml-2 text-[10px] font-normal text-accent">builder</span>}
                        </td>
                        <td className={cx('px-3 py-2 text-right', signClass(r.total_return))}>{spct(r.total_return)}</td>
                        <td className={cx('px-3 py-2 text-right', signClass(r.cagr))}>{spct(r.cagr)}</td>
                        <td className="px-3 py-2 text-right text-neg">{pct(r.max_drawdown)}</td>
                        <td className="px-3 py-2 text-right">{num(r.sharpe)}</td>
                        <td className={cx('px-3 py-2 text-right', signClass(r.options_pnl))}>{smoney(r.options_pnl)}</td>
                        <td className="px-3 py-2 text-right">{r.max_gross_leverage == null ? '—' : `${num(r.max_gross_leverage)}×`}</td>
                        <td className="px-3 py-2 text-right">{int(r.trades)}</td>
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
      {!shown && !running && <p className="text-center text-xs text-faint">Sweeps run around the displayed run ({run.label}).</p>}
    </div>
  )
}

/* ----------------------------------------------------------------------------------------- export */

export function PfExportTab({ run }: { run: PfRun }) {
  const [copied, setCopied] = useState(false)
  const base = runSlug(run)
  const link = 'inline-flex min-h-11 items-center justify-center gap-2 rounded-lg border border-line bg-raised px-3 text-sm text-fg hover:bg-line'
  return (
    <Card>
      <CardHeader title="Export" sub={`Run ${run.id} · saved on the server under results/webapp/`} />
      <div className="grid gap-2 px-4 pb-4 sm:grid-cols-2 xl:grid-cols-4">
        <a href={api.rebalancesCsvUrl(run.id)} download={`${base}-rebalances.csv`} className={link}>
          <Icon name="download" /> Rebalances CSV
          <span className="text-xs text-faint">{run.rebalances.length} rows</span>
        </a>
        {run.config.options ? (
          <a href={api.tradesCsvUrl(run.id)} download={`${base}-trades.csv`} className={link}>
            <Icon name="download" /> Option trades CSV
            <span className="text-xs text-faint">{run.trades.length} rows</span>
          </a>
        ) : (
          <span className={cx(link, 'cursor-not-allowed opacity-50')} title="This run has no options overlay">
            <Icon name="download" /> Option trades CSV
            <span className="text-xs text-faint">no overlay</span>
          </span>
        )}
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
