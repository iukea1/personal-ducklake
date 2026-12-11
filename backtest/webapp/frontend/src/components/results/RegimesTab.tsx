import { useEffect, useMemo, useState } from 'react'
import { api } from '../../api'
import { money, pct, shortDate, signClass, smoney } from '../../lib/format'
import type { BaseRun, RegimeBreakdown, RegimeRow } from '../../types'
import { axisStyle, baseOption, EChart, useIsPhone, usePalette, type ChartOption } from '../EChart'
import { Banner, Card, CardHeader, cx, Skeleton } from '../ui'

const DIMS: { id: 'vix' | 'term' | 'event'; title: string; sub: string }[] = [
  { id: 'vix', title: 'VIX at entry', sub: 'VIX close on the entry session' },
  { id: 'term', title: 'VIX term structure at entry', sub: 'Contango = VIX below VIX3M' },
  { id: 'event', title: 'Macro release inside the trade', sub: 'A scheduled FOMC, CPI or NFP after entry, up to the exit' },
]

/** Trades, win rate and P&L by the market regime at entry (the analysis store's regime_breakdown view). */
export function RegimesTab({ run }: { run: BaseRun }) {
  const [data, setData] = useState<RegimeBreakdown | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    const c = new AbortController()
    setData(null)
    setError(null)
    api
      .regimes(run.id, c.signal)
      .then(setData)
      .catch((e: Error) => e.name !== 'AbortError' && setError(e.message))
    return () => c.abort()
  }, [run.id])

  if (error) return <Banner tone="error">Regime breakdown failed: {error}</Banner>
  if (!data)
    return (
      <div className="grid gap-4 xl:grid-cols-2">
        <Skeleton className="h-[240px]" />
        <Skeleton className="h-[240px]" />
      </div>
    )
  if (!data.total.trades) return <Card className="p-6 text-center text-sm text-muted">No closed trades.</Card>
  return (
    <div className="flex flex-col gap-4">
      <Card>
        <CardHeader
          title="P&L by regime"
          sub={`${data.total.trades} closed trades · total ${smoney(data.total.pnl)} · each group below sums to it`}
        />
        <RegimeBars data={data} />
      </Card>
      <div className="grid gap-4 xl:grid-cols-3">
        {DIMS.map((d) => (
          <Card key={d.id}>
            <CardHeader title={d.title} sub={d.sub} />
            <RegimeTable rows={data.dimensions[d.id] ?? []} total={data.total.pnl} />
          </Card>
        ))}
      </div>
      <p className="text-xs leading-relaxed text-faint">
        Regime at entry from lake.market_regime_daily{data.regime_through ? ` (through ${shortDate(data.regime_through)})` : ''};
        releases from lake.macro_calendar_daily (scheduled FOMC only). Open positions at the end are not counted.
      </p>
    </div>
  )
}

function RegimeTable({ rows, total }: { rows: RegimeRow[]; total: number }) {
  const sum = rows.reduce((a, r) => a + r.pnl, 0)
  return (
    <div className="overflow-x-auto px-4 pb-3">
      <table className="w-full text-sm">
        <thead>
          <tr className="text-left text-xs text-faint">
            <th className="py-1.5 font-medium">Bucket</th>
            <th className="py-1.5 pl-2 text-right font-medium">Trades</th>
            <th className="py-1.5 pl-2 text-right font-medium">Win</th>
            <th className="py-1.5 pl-2 text-right font-medium">P&amp;L</th>
            <th className="hidden py-1.5 pl-2 text-right font-medium sm:table-cell xl:hidden 2xl:table-cell">Avg</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.bucket} className="border-t border-line">
              <td className="py-2 pr-2 whitespace-nowrap text-fg">{r.bucket}</td>
              <td className="py-2 pl-2 text-right tabular-nums">{r.trades}</td>
              <td className="py-2 pl-2 text-right tabular-nums">{pct(r.win_rate, 0)}</td>
              <td className={cx('py-2 pl-2 text-right font-semibold whitespace-nowrap tabular-nums', signClass(r.pnl))}>{smoney(r.pnl)}</td>
              <td className={cx('hidden py-2 pl-2 text-right tabular-nums sm:table-cell xl:hidden 2xl:table-cell', signClass(r.avg_pnl))}>
                {money(r.avg_pnl)}
              </td>
            </tr>
          ))}
          <tr className="border-t border-line-strong text-xs text-muted">
            <td className="py-2">Total</td>
            <td className="py-2 text-right tabular-nums">{rows.reduce((a, r) => a + r.trades, 0)}</td>
            <td />
            <td className={cx('py-2 text-right tabular-nums', Math.abs(sum - total) > 0.01 && 'text-neg')}>
              {smoney(sum)}
            </td>
            <td className="hidden sm:table-cell xl:hidden 2xl:table-cell" />
          </tr>
        </tbody>
      </table>
    </div>
  )
}

function RegimeBars({ data }: { data: RegimeBreakdown }) {
  const pal = usePalette()
  const phone = useIsPhone()
  const option = useMemo<ChartOption>(() => {
    const cats: string[] = []
    const vals: { value: number; trades: number; win: number | null; dim: string }[] = []
    for (const d of DIMS) {
      for (const r of data.dimensions[d.id] ?? []) {
        cats.push(r.bucket)
        vals.push({ value: r.pnl, trades: r.trades, win: r.win_rate, dim: d.title })
      }
    }
    const b = baseOption(pal, phone)
    return {
      ...b,
      grid: { ...b.grid, top: 12 },
      tooltip: {
        ...b.tooltip,
        formatter: (ps: { dataIndex: number }[]) => {
          const v = vals[ps[0].dataIndex]
          return `<div style="opacity:.7">${v.dim}</div><b>${cats[ps[0].dataIndex]}</b>: <b style="color:${
            v.value >= 0 ? pal.pos : pal.neg
          }">${smoney(v.value)}</b><br/>${v.trades} trades · win ${pct(v.win, 0)}`
        },
      },
      xAxis: {
        type: 'category',
        data: cats,
        ...axisStyle(pal),
        axisLabel: { color: pal.faint, interval: 0, fontSize: phone ? 9 : 11, rotate: phone ? 35 : 0 },
      },
      yAxis: { type: 'value', ...axisStyle(pal, phone), axisLabel: { color: pal.faint, formatter: (v: number) => smoney(v) } },
      series: [
        {
          type: 'bar',
          data: vals.map((v, i) => ({
            value: v.value,
            itemStyle: {
              color: v.value >= 0 ? pal.pos : pal.neg,
              borderRadius: 2,
              opacity: i < (data.dimensions.vix?.length ?? 0) ? 1 : i < (data.dimensions.vix?.length ?? 0) + (data.dimensions.term?.length ?? 0) ? 0.8 : 0.6,
            },
          })),
          barMaxWidth: 28,
        },
      ],
    }
  }, [data, pal, phone])
  return (
    <div className="px-2 pb-2">
      <EChart option={option} height={phone ? 190 : 220} />
    </div>
  )
}
