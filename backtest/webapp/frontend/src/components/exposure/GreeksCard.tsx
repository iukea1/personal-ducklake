import { useEffect, useMemo, useState } from 'react'
import { ApiError } from '../../api'
import { kmoney, longDate, money, num, pct, shortDate, smoney } from '../../lib/format'
import { axisStyle, baseOption, EChart, useIsPhone, usePalette, type ChartOption } from '../EChart'
import { Banner, Button, Card, CardHeader, cx, Icon, Segmented, Skeleton, Spinner, Tile } from '../ui'
import { exposureApi, type GreekKey, type GreekLeg, type GreeksDay, type GreeksSeries } from './exposureApi'

/* Greeks exposure over time (GET /api/runs/{id}/greeks): per session, net delta / gamma / vega / theta of the open
   option legs (IV re-solved from each day's mark) plus stock delta, total or by underlying, with the drawdown. */

const METRICS: { id: GreekKey; label: string; short: string; fmt: (x: number | null | undefined) => string; help: string }[] = [
  { id: 'delta_usd', label: '$ delta', short: 'Δ $', fmt: kmoney, help: 'share-equivalent delta × the underlying’s close, plus stock value' },
  { id: 'delta_shares', label: 'Δ shares', short: 'Δ sh', fmt: (x) => num(x, 0), help: 'contracts × 100 × Δ, plus shares held' },
  { id: 'gamma_usd_1pct', label: 'Γ $ / 1%', short: 'Γ', fmt: kmoney, help: 'change of $ delta for a +1% move of the underlying' },
  { id: 'vega_usd', label: 'Vega $ / vol pt', short: 'Vega', fmt: (x) => money(x), help: 'P&L for +1 vol point on every leg' },
  { id: 'theta_usd', label: 'Θ $ / day', short: 'Θ', fmt: (x) => money(x), help: 'P&L for one calendar day passing, spot and vol unchanged' },
]

const cache = new Map<string, GreeksSeries>()

export function GreeksCard({ runId }: { runId: string }) {
  const pal = usePalette()
  const phone = useIsPhone()
  const [data, setData] = useState<GreeksSeries | null>(cache.get(runId) ?? null)
  const [err, setErr] = useState<string | null>(null)
  const [metric, setMetric] = useState<GreekKey>('delta_usd')
  const [view, setView] = useState<'total' | 'by'>('total')
  const [day, setDay] = useState<string | null>(null)

  useEffect(() => {
    if (cache.has(runId)) {
      setData(cache.get(runId)!)
      return
    }
    const ctrl = new AbortController()
    setData(null)
    setErr(null)
    exposureApi
      .greeks(runId, ctrl.signal)
      .then((g) => {
        cache.set(runId, g)
        setData(g)
      })
      .catch((e) => {
        if ((e as Error).name !== 'AbortError') setErr(e instanceof ApiError ? e.message : String(e))
      })
    return () => ctrl.abort()
  }, [runId])

  // default day: the last session with an open leg
  useEffect(() => {
    if (!data || day) return
    const c = data.counts.legs
    for (let i = c.length - 1; i >= 0; i--)
      if (c[i] > 0) {
        setDay(data.dates[i])
        return
      }
  }, [data, day])

  const multi = (data?.summary.symbols.length ?? 0) > 1
  const m = METRICS.find((x) => x.id === metric)!
  const byView = view === 'by' && !!data && data.summary.symbols.length > 0

  const option = useMemo<ChartOption | null>(() => {
    if (!data) return null
    const b = baseOption(pal, phone)
    const series: object[] = []
    if (byView) {
      data.summary.symbols.forEach((s, i) => {
        const v = data.by_symbol[s]?.[metric]
        if (!v) return
        series.push({ name: s, type: 'line', data: v, showSymbol: false, lineStyle: { width: 1.4, color: pal.series[i % pal.series.length] }, itemStyle: { color: pal.series[i % pal.series.length] } })
      })
    } else {
      series.push({
        name: multi && metric === 'delta_shares' ? 'Total (mixed underlyings)' : 'Total',
        type: 'line',
        data: data.total[metric],
        showSymbol: false,
        lineStyle: { width: 1.7, color: pal.accent },
        itemStyle: { color: pal.accent },
        areaStyle: { color: pal.accent, opacity: 0.1 },
      })
      const stock = data.total.stock_delta_usd.some((x) => x)
      if (stock && (metric === 'delta_usd' || metric === 'delta_shares')) {
        const k = metric === 'delta_usd' ? 'usd' : 'shares'
        series.push({ name: 'Options', type: 'line', data: data.total[`option_delta_${k}`], showSymbol: false, lineStyle: { width: 1, type: 'dashed', color: pal.series[1] }, itemStyle: { color: pal.series[1] } })
        series.push({ name: 'Stock', type: 'line', data: data.total[`stock_delta_${k}`], showSymbol: false, lineStyle: { width: 1, type: 'dotted', color: pal.series[2] }, itemStyle: { color: pal.series[2] } })
      }
    }
    series.push({
      name: 'Drawdown',
      type: 'line',
      yAxisIndex: 1,
      data: data.drawdown,
      showSymbol: false,
      lineStyle: { width: 0.8, color: pal.neg, opacity: 0.7 },
      itemStyle: { color: pal.neg },
      areaStyle: { color: pal.neg, opacity: 0.08 },
      z: 1,
    })
    const di = day ? data.dates.indexOf(day) : -1
    if (di >= 0)
      (series[0] as Record<string, unknown>).markLine = {
        symbol: 'none',
        silent: true,
        data: [{ xAxis: di }],
        lineStyle: { color: pal.faint, type: 'dashed', width: 1 },
        label: { formatter: shortDate(day), color: pal.faint, fontSize: 10, position: 'insideEndTop' },
      }
    return {
      ...b,
      grid: { ...b.grid, top: phone ? 48 : 36 },
      tooltip: {
        ...b.tooltip,
        formatter: (ps: { seriesName: string; value: number | null; axisValue: string; color: string }[]) => {
          if (!ps.length) return ''
          const i = data.dates.indexOf(ps[0].axisValue)
          const lines = ps.map(
            (p) => `<span style="color:${p.color}">●</span> ${p.seriesName}: <b>${p.seriesName === 'Drawdown' ? pct(p.value, 1) : m.fmt(p.value)}</b>`,
          )
          const c = data.counts
          const q = i >= 0 && c.legs[i] ? `<br/><span style="color:${pal.faint}">${c.legs[i]} legs${c.stale[i] ? ` · ${c.stale[i]} stale` : ''}${c.model[i] ? ` · ${c.model[i]} model` : ''}${c.no_iv[i] ? ` · ${c.no_iv[i]} no IV` : ''}</span>` : ''
          return `${longDate(ps[0].axisValue)}<br/>${lines.join('<br/>')}${q}`
        },
      },
      legend: { ...b.legend, type: 'scroll', left: 0, right: 0 },
      xAxis: {
        type: 'category',
        data: data.dates,
        boundaryGap: false,
        ...axisStyle(pal),
        splitLine: { show: false },
        axisLabel: { color: pal.faint, hideOverlap: true, formatter: (v: string) => shortDate(v) },
      },
      yAxis: [
        { type: 'value', ...axisStyle(pal, phone), axisLabel: { color: pal.faint, formatter: (v: number) => m.fmt(v) } },
        { type: 'value', max: 0, ...axisStyle(pal, phone), splitLine: { show: false }, axisLabel: { color: pal.faint, formatter: (v: number) => pct(v, 0) } },
      ],
      dataZoom: [{ type: 'inside' }],
      series,
    }
  }, [data, pal, phone, metric, byView, multi, m, day])

  const counts = useMemo(() => {
    if (!data) return null
    const s = data.summary
    if (!s.stale && !s.model && !s.no_iv) return null
    const b = baseOption(pal, phone)
    return {
      ...b,
      grid: { ...b.grid, top: 22, bottom: 4 },
      legend: { ...b.legend, data: ['Stale mark', 'Model mark', 'No IV from the mark'] },
      tooltip: { ...b.tooltip },
      xAxis: { type: 'category', data: data.dates, ...axisStyle(pal), axisLabel: { show: false }, splitLine: { show: false } },
      yAxis: { type: 'value', minInterval: 1, ...axisStyle(pal, true), axisLabel: { color: pal.faint } },
      dataZoom: [{ type: 'inside' }],
      series: [
        { name: 'Stale mark', type: 'bar', stack: 'q', data: data.counts.stale, itemStyle: { color: pal.warn }, barMaxWidth: 6 },
        { name: 'Model mark', type: 'bar', stack: 'q', data: data.counts.model, itemStyle: { color: pal.series[3] }, barMaxWidth: 6 },
        { name: 'No IV from the mark', type: 'bar', stack: 'q', data: data.counts.no_iv, itemStyle: { color: pal.neg }, barMaxWidth: 6 },
      ],
    } as ChartOption
  }, [data, pal, phone])

  const stats = useMemo(() => {
    if (!data) return null
    const v = data.total[metric]
    const live = v.filter((x, i): x is number => x !== null && data.counts.legs[i] + (data.total.stock_delta_usd[i] ? 1 : 0) > 0)
    if (!live.length) return null
    const avg = live.reduce((a, x) => a + x, 0) / live.length
    return { avg, min: Math.min(...live), max: Math.max(...live), last: v[v.length - 1], n: live.length }
  }, [data, metric])

  if (err)
    return (
      <Card>
        <CardHeader title="Greeks exposure" />
        <div className="px-4 pb-4">
          <Banner tone="error">{err}</Banner>
        </div>
      </Card>
    )
  if (!data || !option)
    return (
      <Card>
        <CardHeader title="Greeks exposure" sub="Re-pricing every open leg from the audit journal…" />
        <div className="px-4 pb-4">
          <Skeleton className="h-[320px]" />
        </div>
      </Card>
    )

  const s = data.summary
  return (
    <Card>
      <CardHeader
        title="Greeks exposure"
        sub={`Open option legs re-priced each session (${s.pricing_model === 'binomial' ? 'CRR American tree' : 'Black-Scholes'}, IV solved from that day’s mark with the run’s rate and dividend conventions) plus stock delta; drawdown on the right axis.`}
      />
      <div className="flex flex-col gap-2 px-4 pb-3 sm:flex-row sm:items-center">
        <div className="min-w-0 flex-1">
          <Segmented label="Greek" size="sm" value={metric} onChange={setMetric} options={METRICS.map((x) => ({ value: x.id, label: phone ? x.short : x.label }))} />
        </div>
        <div className="sm:w-64">
          <Segmented
            label="Breakdown"
            size="sm"
            value={view}
            onChange={setView}
            options={[
              { value: 'total', label: 'Total' },
              { value: 'by', label: `By underlying${multi ? ` (${s.symbols.length})` : ''}` },
            ]}
          />
        </div>
      </div>
      {stats && (
        <div className="grid grid-cols-2 gap-2 px-4 pb-2 sm:grid-cols-4">
          <Tile label={`Avg ${m.short}`} value={m.fmt(stats.avg)} sub={`${stats.n} sessions with positions`} />
          <Tile label={`Min ${m.short}`} value={m.fmt(stats.min)} />
          <Tile label={`Max ${m.short}`} value={m.fmt(stats.max)} />
          <Tile label="Leg-days" value={num(s.leg_days, 0)} sub={`${s.bar} bar · ${s.stale} stale · ${s.model} model`} wrapSub />
        </div>
      )}
      <div className="px-2">
        <EChart option={option} height={phone ? 260 : 320} group={`greeks-${runId}`} onClick={(p) => setDay(data.dates[p.dataIndex] ?? null)} />
      </div>
      <p className="px-4 pt-1 text-xs text-faint">{m.label}: {m.help}. Click a point (or step with the arrows below) for that session’s legs.</p>
      {counts ? (
        <div className="px-2 pt-2">
          <EChart option={counts} height={84} group={`greeks-${runId}`} />
        </div>
      ) : (
        <p className="px-4 pt-1 text-xs text-faint">All {num(s.leg_days, 0)} leg-days were marked at that session’s bar and every IV solved from its mark.</p>
      )}
      <MarkNote data={data} />
      <DayLegs runId={runId} data={data} day={day} setDay={setDay} />
    </Card>
  )
}

function MarkNote({ data }: { data: GreeksSeries }) {
  const s = data.summary
  if (!s.stale && !s.model && !s.no_iv && !s.intrinsic) return null
  return (
    <div className="px-4 pt-2 text-xs text-muted">
      <span className="font-medium text-fg">Marks:</span> {s.stale} stale leg-days (no bar: the last close is carried, so the IV of the leg’s last
      bar is carried too) · {s.model} model marks (IV solved from the model price) · {s.no_iv} leg-days whose mark gave no IV (outside the model’s
      range, e.g. a deep ITM close below intrinsic): {s.carried - s.stale > 0 ? `${s.carried - s.stale} used the leg’s last IV` : 'none needed a fallback'}
      {s.intrinsic ? `, ${s.intrinsic} had none and use intrinsic greeks (Δ ±1, the rest 0)` : ''}.
      {s.no_iv_examples && s.no_iv_examples.length > 0 && (
        <details className="mt-1">
          <summary className="cursor-pointer text-faint hover:text-fg">Legs without an IV from their mark ({s.no_iv_examples.length}{s.no_iv > s.no_iv_examples.length ? ` of ${s.no_iv}` : ''})</summary>
          <div className="mt-1 overflow-x-auto">
            <table className="w-full text-[11px] tabular-nums">
              <thead>
                <tr className="text-faint">
                  {['Date', 'Contract', 'Mark', 'S', 'K', 'Intrinsic', 'DTE', 'IV used'].map((h) => (
                    <th key={h} className="px-1.5 py-0.5 text-left font-medium">{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {s.no_iv_examples.map((x) => (
                  <tr key={x.date + x.contract} className="border-t border-line">
                    <td className="px-1.5 py-0.5">{x.date}</td>
                    <td className="px-1.5 py-0.5 font-mono">{x.contract}</td>
                    <td className="px-1.5 py-0.5">{num(x.mark)}</td>
                    <td className="px-1.5 py-0.5">{num(x.S)}</td>
                    <td className="px-1.5 py-0.5">{num(x.strike)}</td>
                    <td className="px-1.5 py-0.5">{num(x.intrinsic)}</td>
                    <td className="px-1.5 py-0.5">{num(x.T_days, 0)}</td>
                    <td className="px-1.5 py-0.5">{x.iv_source}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      )}
    </div>
  )
}

/* -------------------------------------------------------------------------------------------- one session */

// standard normal CDF (Abramowitz-Stegun 7.1.26 erf, |error| < 1.5e-7): the browser's own Black-Scholes check
function ncdf(x: number): number {
  const z = Math.abs(x) / Math.SQRT2
  const t = 1 / (1 + 0.3275911 * z)
  const y = 1 - ((((1.061405429 * t - 1.453152027) * t + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t * Math.exp(-z * z)
  return 0.5 * (1 + (x >= 0 ? y : -y))
}

function bsDelta(l: GreekLeg): { d1: number; delta: number } | null {
  const sig = l.iv_used
  if (!sig || !(l.S > 0) || !(l.strike > 0)) return null
  const T = Math.max(l.T, 1e-6)
  const d1 = (Math.log(l.S / l.strike) + (l.r - l.q + 0.5 * sig * sig) * T) / (sig * Math.sqrt(T))
  const eq = Math.exp(-l.q * T)
  return { d1, delta: l.kind === 'C' ? eq * ncdf(d1) : -eq * ncdf(-d1) }
}

function DayLegs({ runId, data, day, setDay }: { runId: string; data: GreeksSeries; day: string | null; setDay: (d: string) => void }) {
  const [d, setD] = useState<GreeksDay | null>(null)
  const [loading, setLoading] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  useEffect(() => {
    if (!day) return
    const ctrl = new AbortController()
    setLoading(true)
    setErr(null)
    exposureApi
      .greeksDay(runId, day, ctrl.signal)
      .then((x) => {
        setD(x)
        setLoading(false)
      })
      .catch((e) => {
        if ((e as Error).name === 'AbortError') return
        setErr((e as Error).message)
        setLoading(false)
      })
    return () => ctrl.abort()
  }, [runId, day])
  const i = day ? data.dates.indexOf(day) : -1
  const step = (k: number) => {
    let j = i + k
    while (j >= 0 && j < data.dates.length && !data.counts.legs[j] && !data.total.stock_delta_usd[j]) j += k
    if (j >= 0 && j < data.dates.length) setDay(data.dates[j])
  }
  const bs = data.summary.pricing_model !== 'binomial'
  return (
    <div className="mt-3 border-t border-line">
      <div className="flex flex-wrap items-center justify-between gap-2 px-4 pt-3 pb-2">
        <div className="min-w-0">
          <h4 className="text-sm font-semibold text-fg">{day ? longDate(day) : 'Pick a session'}</h4>
          <div className="text-xs text-faint">Each open leg with the inputs it was re-priced with; Δ $ = contracts × 100 × Δ × S</div>
        </div>
        <div className="flex items-center gap-1">
          <Button variant="ghost" aria-label="Previous session with positions" onClick={() => step(-1)} disabled={i <= 0}>
            <Icon name="chev" className="size-4 rotate-90" />
          </Button>
          <input
            type="date"
            aria-label="Session"
            className="h-9 rounded-md border border-line bg-panel-2 px-2 text-sm text-fg"
            min={data.dates[0]}
            max={data.dates[data.dates.length - 1]}
            value={day ?? ''}
            onChange={(e) => {
              const v = e.target.value
              const j = data.dates.findIndex((x) => x >= v)
              if (j >= 0) setDay(data.dates[j])
            }}
          />
          <Button variant="ghost" aria-label="Next session with positions" onClick={() => step(1)} disabled={i < 0 || i >= data.dates.length - 1}>
            <Icon name="chev" className="size-4 -rotate-90" />
          </Button>
          {loading && <Spinner className="size-4 text-faint" />}
        </div>
      </div>
      {err && (
        <div className="px-4 pb-3">
          <Banner tone="error">{err}</Banner>
        </div>
      )}
      {d && d.date === day && (
        <>
          {d.legs.length === 0 ? (
            <p className="px-4 pb-3 text-xs text-faint">No open option legs this session.</p>
          ) : (
            <div className="overflow-x-auto pb-2">
              <table className="w-full text-xs tabular-nums" aria-label="Legs on this session">
                <thead>
                  <tr className="border-b border-line text-faint">
                    {['Contract', 'Pos', 'Mark', 'How', 'S', 'K', 'DTE', 'r', 'q', 'IV', 'Δ', 'Γ', 'Vega $', 'Θ $/d', 'Δ sh', 'Δ $'].map((h, k) => (
                      <th key={h} className={cx('px-1.5 py-1.5 font-medium whitespace-nowrap', k === 0 ? 'pl-4 text-left' : 'text-right')}>
                        {h}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {d.legs.map((l) => (
                    <tr key={`${l.pid}-${l.contract}`} className="border-b border-line last:border-0">
                      <td className="px-1.5 py-1 pl-4 font-mono whitespace-nowrap text-fg">{l.contract}</td>
                      <td className={cx('px-1.5 py-1 text-right', l.side < 0 ? 'text-neg' : 'text-pos')}>{l.side * l.qty > 0 ? '+' : ''}{l.side * l.qty}</td>
                      <td className="px-1.5 py-1 text-right">{num(l.mark)}</td>
                      <td className={cx('px-1.5 py-1 text-right whitespace-nowrap', l.how === 'bar' ? 'text-muted' : 'text-warn')}>
                        {l.how}
                        {l.how !== 'bar' && l.bar_date ? ` (${shortDate(l.bar_date)})` : ''}
                      </td>
                      <td className="px-1.5 py-1 text-right">{num(l.S)}</td>
                      <td className="px-1.5 py-1 text-right">{num(l.strike, l.strike % 1 ? 2 : 0)}</td>
                      <td className="px-1.5 py-1 text-right">{num(l.T * 365, 0)}</td>
                      <td className="px-1.5 py-1 text-right">{pct(l.r, 2)}</td>
                      <td className="px-1.5 py-1 text-right">{pct(l.q, 2)}</td>
                      <td className={cx('px-1.5 py-1 text-right whitespace-nowrap', l.iv_source !== 'mark' && 'text-warn')} title={`IV from: ${l.iv_source}`}>
                        {l.iv_used === null ? '—' : pct(l.iv_used, 1)}
                        {l.iv_source !== 'mark' ? '*' : ''}
                      </td>
                      <td className="px-1.5 py-1 text-right">{num(l.delta, 4)}</td>
                      <td className="px-1.5 py-1 text-right">{num(l.gamma, 5)}</td>
                      <td className="px-1.5 py-1 text-right">{money(l.vega_usd)}</td>
                      <td className="px-1.5 py-1 text-right">{smoney(l.theta_usd)}</td>
                      <td className="px-1.5 py-1 text-right">{num(l.delta_shares, 1)}</td>
                      <td className="px-1.5 py-1 text-right font-medium text-fg">{kmoney(l.delta_usd)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {bs && d.legs[0] && (() => {
            const l = d.legs[0]
            const c = bsDelta(l)
            if (!c) return null
            return (
              <p className="px-4 pb-2 text-[11px] text-faint">
                Check, first leg: d1 = [ln({num(l.S)}/{num(l.strike)}) + ({pct(l.r, 3)} − {pct(l.q, 3)} + ½·{pct(l.iv_used, 2)}²)·{num(l.T, 5)}] / ({pct(l.iv_used, 2)}·√{num(l.T, 5)}) ={' '}
                {num(c.d1, 4)} → Δ = {l.kind === 'C' ? 'e^(−qT)·N(d1)' : '−e^(−qT)·N(−d1)'} = {num(c.delta, 4)} in the browser vs {num(l.delta, 4)} from the server.
              </p>
            )
          })()}
          {Object.keys(d.by_symbol).length > 0 && (
            <div className="flex flex-wrap gap-x-4 gap-y-1 px-4 pb-4 text-xs text-muted">
              {Object.entries(d.by_symbol).map(([s, g]) => (
                <span key={s} className="tabular-nums">
                  <span className="font-medium text-fg">{s}</span> Δ {num(g.delta_shares, 0)} sh
                  {g.stock_delta_shares ? ` (stock ${num(g.stock_delta_shares, 0)})` : ''} · {kmoney(g.delta_usd)} · vega {money(g.vega_usd)} · Θ {smoney(g.theta_usd)}/d
                </span>
              ))}
            </div>
          )}
        </>
      )}
    </div>
  )
}
