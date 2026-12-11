import { useEffect, useMemo, useState } from 'react'
import { ApiError, req } from '../../api'
import { kmoney, money, shortDate, signClass, smoney } from '../../lib/format'
import { axisStyle, baseOption, EChart, useIsPhone, usePalette, type ChartOption } from '../EChart'
import { Banner, Button, Card, CardHeader, cx, Icon, Skeleton } from '../ui'
import { openTradeJournal } from '../journal/focus'
import type { BarRows, Waterfall as Wf } from './types'
import { esc } from './kit'

const enc = encodeURIComponent

/** P&L waterfall: start equity → one bar per journal category → final equity; click a bar for its rows. */
export function Waterfall({ runId, kind, wf }: { runId: string; kind: 'options' | 'portfolio'; wf: Wf }) {
  const pal = usePalette()
  const phone = useIsPhone()
  const [sel, setSel] = useState<string | null>(null)
  const bars = wf.bars
  const option = useMemo<ChartOption>(() => {
    const b = baseOption(pal, phone)
    const cats = ['Start equity', ...bars.map((x) => x.label), 'Final equity']
    const vals = [wf.start_equity, ...bars.map((x) => x.value), wf.final_equity]
    const base: number[] = []
    const len: { value: number; itemStyle: { color: string; borderRadius: number; opacity?: number; borderColor?: string; borderWidth?: number } }[] = []
    let cum = wf.start_equity
    const levels = [wf.start_equity, wf.final_equity]
    for (const x of bars) {
      levels.push(cum, cum + x.value)
      cum += x.value
    }
    const lo = Math.min(...levels)
    const hi = Math.max(...levels)
    const span = Math.max(hi - lo, Math.abs(hi) * 0.01, 1)
    // the axis starts near the lowest level (not at 0), so the steps stay readable next to the equity totals
    const axisMin = Math.max(0, lo - span * 0.25)
    const total = (v: number) => ({ base: axisMin, len: Math.max(v - axisMin, 0) })
    const t0 = total(wf.start_equity)
    base.push(t0.base)
    len.push({ value: t0.len, itemStyle: { color: pal.accent, borderRadius: 3, opacity: 0.85 } })
    cum = wf.start_equity
    for (const x of bars) {
      base.push(Math.min(cum, cum + x.value))
      const isSel = sel === x.id
      len.push({
        value: Math.abs(x.value),
        itemStyle: {
          color: x.value >= 0 ? pal.pos : pal.neg,
          borderRadius: 3,
          opacity: sel && !isSel ? 0.45 : 1,
          ...(isSel ? { borderColor: pal.text, borderWidth: 1.5 } : {}),
        },
      })
      cum += x.value
    }
    const t1 = total(wf.final_equity)
    base.push(t1.base)
    len.push({ value: t1.len, itemStyle: { color: pal.accent, borderRadius: 3, opacity: 0.85 } })
    return {
      ...b,
      grid: { ...b.grid, top: 8, right: phone ? 12 : 96 },
      tooltip: {
        ...b.tooltip,
        trigger: 'axis',
        axisPointer: { type: 'shadow' },
        formatter: (ps: { dataIndex: number }[]) => {
          const i = ps[0].dataIndex
          const bar = i > 0 && i <= bars.length ? bars[i - 1] : null
          const v = vals[i]
          const head = `<b>${esc(cats[i])}</b>: <b style="color:${bar ? (v >= 0 ? pal.pos : pal.neg) : pal.text}">${bar ? smoney(v, 2) : money(v, 2)}</b>`
          if (!bar) return head
          const ks = Object.entries(bar.kinds)
            .map(([k, n]) => `${esc(k)} ×${n}`)
            .join(', ')
          return `${head}<br/><span style="color:${pal.muted}">${bar.rows.toLocaleString()} row${bar.rows === 1 ? '' : 's'}${ks ? `: ${ks}` : ''}</span><div style="max-width:320px;white-space:normal;color:${pal.faint};margin-top:4px">${esc(bar.definition)}</div><div style="color:${pal.accent};margin-top:2px">click for the rows</div>`
        },
      },
      xAxis: {
        type: 'value',
        min: axisMin,
        ...axisStyle(pal, phone),
        axisLabel: { color: pal.faint, formatter: kmoney, hideOverlap: true },
      },
      yAxis: {
        type: 'category',
        data: cats,
        inverse: true,
        triggerEvent: true,
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: { color: pal.muted, fontSize: phone ? 10 : 12 },
      },
      series: [
        // the transparent base is clickable too, so a click anywhere left of a step selects it
        { type: 'bar', stack: 'w', stackStrategy: 'all', data: base, itemStyle: { color: 'transparent' }, emphasis: { disabled: true }, cursor: 'pointer', barWidth: '60%', barMaxWidth: 22 },
        {
          type: 'bar',
          stack: 'w',
          stackStrategy: 'all',
          data: len,
          cursor: 'pointer',
          barMaxWidth: 22,
          label: {
            show: !phone,
            position: 'right',
            color: pal.muted,
            formatter: (p: { dataIndex: number }) => {
              const i = p.dataIndex
              return i === 0 || i === cats.length - 1 ? money(vals[i]) : smoney(vals[i])
            },
          },
        },
      ],
    }
  }, [bars, wf, pal, phone, sel])

  const resid = wf.residual
  const ok = Math.abs(resid) <= 0.01
  const selBar = bars.find((x) => x.id === sel) ?? null
  return (
    <Card>
      <CardHeader
        title="P&L waterfall"
        sub={`${money(wf.start_equity)} → ${money(wf.final_equity, 2)}: every journal row in exactly one bar. Click a bar for the rows behind it. The axis starts near the lowest level, not at 0.`}
        right={
          <span
            className={cx(
              'inline-flex items-center gap-1 rounded-full px-2 py-px text-[11px] font-medium tabular-nums',
              ok ? 'bg-pos/15 text-pos' : 'bg-neg-soft text-neg',
            )}
            title={`final equity − (start + Σ bars) = ${resid}`}
          >
            <Icon name={ok ? 'check' : 'warn'} className="size-3" />
            {ok ? 'reconciles' : 'does not reconcile'} · residual {resid === 0 ? '0' : resid.toExponential(1)}
          </span>
        }
      />
      <div className="px-2 pb-1">
        <EChart
          option={option}
          height={Math.max(phone ? 220 : 240, (bars.length + 2) * (phone ? 26 : 30) + 40)}
          onClick={(p) => {
            // a bar (or its transparent base) or the category label
            const q = p as unknown as { componentType?: string; value?: unknown; dataIndex?: number }
            const i = q.componentType === 'yAxis' ? bars.findIndex((x) => x.label === q.value) + 1 : (q.dataIndex ?? -1)
            if (i < 1 || i > bars.length) return
            const id = bars[i - 1].id
            setSel(sel === id ? null : id)
          }}
        />
      </div>
      <div className="flex flex-wrap gap-x-5 gap-y-1 border-t border-line px-4 py-2.5 text-xs text-muted tabular-nums">
        <span>
          start + Σ bars <b className="text-fg">{money(wf.start_equity + wf.sum_bars, 2)}</b>
        </span>
        <span>
          final equity (journal) <b className="text-fg">{money(wf.final_equity, 2)}</b>
        </span>
        {wf.final_equity_stats !== null && (
          <span>
            final equity (stats) <b className="text-fg">{money(wf.final_equity_stats, 2)}</b>
          </span>
        )}
        <span>
          residual <b className={ok ? 'text-pos' : 'text-neg'}>{resid.toExponential(2)}</b>
          {wf.residual_stats !== null && <> · vs stats {wf.residual_stats.toExponential(2)}</>}
        </span>
        {wf.friction_approx_rows > 0 && (
          <span className="text-warn">
            slippage / impact of {wf.friction_approx_rows} rows parsed from the fill rule (run saved before exact amounts)
          </span>
        )}
      </div>
      {selBar && <BarRowsPanel runId={runId} kind={kind} bar={selBar} onClose={() => setSel(null)} />}
      <BarTable bars={bars} wf={wf} sel={sel} onSel={(id) => setSel(sel === id ? null : id)} />
    </Card>
  )
}

function BarTable({ bars, wf, sel, onSel }: { bars: Wf['bars']; wf: Wf; sel: string | null; onSel: (id: string) => void }) {
  return (
    <details className="border-t border-line">
      <summary className="cursor-pointer px-4 py-2.5 text-xs text-muted hover:text-fg">Bar definitions (journal row kinds behind each bar)</summary>
      <div className="overflow-x-auto px-4 pb-3">
        <table className="w-full text-xs">
          <thead>
            <tr className="text-left text-[11px] tracking-wide text-faint uppercase">
              <th className="py-1.5 pr-2 font-medium">Bar</th>
              <th className="py-1.5 pr-2 text-right font-medium">Amount</th>
              <th className="py-1.5 pr-2 text-right font-medium">Rows</th>
              <th className="py-1.5 font-medium">Definition</th>
            </tr>
          </thead>
          <tbody>
            {bars.map((b) => (
              <tr
                key={b.id}
                onClick={() => onSel(b.id)}
                className={cx('cursor-pointer border-t border-line align-top hover:bg-panel-2', sel === b.id && 'bg-panel-2')}
              >
                <td className="py-1.5 pr-2 font-medium whitespace-nowrap text-fg">{b.label}</td>
                <td className={cx('py-1.5 pr-2 text-right whitespace-nowrap tabular-nums', signClass(b.value))}>{smoney(b.value, 2)}</td>
                <td className="py-1.5 pr-2 text-right tabular-nums">{b.rows.toLocaleString()}</td>
                <td className="py-1.5 text-muted">{b.definition}</td>
              </tr>
            ))}
            <tr className="border-t border-line-strong">
              <td className="py-1.5 pr-2 font-semibold text-fg">Σ bars</td>
              <td className={cx('py-1.5 pr-2 text-right font-semibold tabular-nums', signClass(wf.sum_bars))}>{smoney(wf.sum_bars, 2)}</td>
              <td />
              <td className="py-1.5 text-muted">{wf.identity}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </details>
  )
}

/** The journal rows behind one bar (largest first), each clickable into the Journal tab. */
function BarRowsPanel({ runId, kind, bar, onClose }: { runId: string; kind: 'options' | 'portfolio'; bar: Wf['bars'][number]; onClose: () => void }) {
  const [data, setData] = useState<BarRows | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [sort, setSort] = useState<'amount' | 'date'>('amount')
  useEffect(() => {
    let live = true
    setData(null)
    setErr(null)
    req<BarRows>('GET', `/api/runs/${enc(runId)}/anatomy/rows?bar=${enc(bar.id)}&limit=200&sort=${sort}`)
      .then((r) => live && setData(r))
      .catch((e: ApiError) => live && setErr(e.message))
    return () => {
      live = false
    }
  }, [runId, bar.id, sort])
  const kinds = Object.keys(bar.kinds).join(',')
  const firstDate = data?.rows.length ? [...data.rows].sort((a, b) => (a.date < b.date ? -1 : 1))[0].date : null
  return (
    <div className="fade-in border-t border-line">
      <div className="flex flex-wrap items-center justify-between gap-2 px-4 pt-3 pb-2">
        <div className="min-w-0">
          <div className="text-sm font-semibold text-fg">
            {bar.label} <span className={cx('tabular-nums', signClass(bar.value))}>{smoney(bar.value, 2)}</span>
          </div>
          <div className="text-xs text-faint">{bar.definition}</div>
        </div>
        <div className="flex items-center gap-2">
          <div className="flex rounded-md border border-line bg-panel-2 p-0.5 text-xs" role="radiogroup" aria-label="Sort rows">
            {(['amount', 'date'] as const).map((s) => (
              <button
                key={s}
                type="button"
                role="radio"
                aria-checked={sort === s}
                onClick={() => setSort(s)}
                className={cx('min-h-8 rounded px-2 sm:min-h-7', sort === s ? 'bg-raised font-medium text-fg' : 'text-muted hover:text-fg')}
              >
                {s === 'amount' ? 'Largest' : 'By date'}
              </button>
            ))}
          </div>
          {kinds && (
            <Button
              variant="subtle"
              onClick={() =>
                openTradeJournal(kind, { runId, pid: null, date: firstDate ?? '', kind: kinds, label: `Anatomy: ${bar.label}` })
              }
              className="text-xs"
            >
              <Icon name="open" className="size-3.5" /> Journal
            </Button>
          )}
          <Button variant="ghost" aria-label="Close rows" onClick={onClose} className="px-2">
            <Icon name="close" />
          </Button>
        </div>
      </div>
      {err ? (
        <div className="px-4 pb-3">
          <Banner tone="error">{err}</Banner>
        </div>
      ) : !data ? (
        <div className="px-4 pb-3">
          <Skeleton className="h-32" />
        </div>
      ) : (
        <div className="max-h-[360px] overflow-auto">
          <table className="w-full text-xs">
            <thead className="sticky top-0 bg-panel">
              <tr className="border-y border-line text-left text-[11px] tracking-wide text-faint uppercase">
                <th className="px-4 py-1.5 font-medium">Date</th>
                <th className="px-2 py-1.5 font-medium">Kind</th>
                <th className="px-2 py-1.5 font-medium">What</th>
                <th className="px-2 py-1.5 text-right font-medium whitespace-nowrap">Cash Δ</th>
                <th className="px-4 py-1.5 text-right font-medium whitespace-nowrap">In this bar</th>
              </tr>
            </thead>
            <tbody>
              {data.end && (
                <tr className="border-b border-line/60 bg-panel-2/60">
                  <td className="px-4 py-1.5 text-faint">end</td>
                  <td className="px-2 py-1.5 text-faint">snapshot</td>
                  <td className="px-2 py-1.5 text-fg">{data.end.label}</td>
                  <td />
                  <td className={cx('px-4 py-1.5 text-right font-medium tabular-nums', signClass(data.end.amount))}>{smoney(data.end.amount, 2)}</td>
                </tr>
              )}
              {data.rows.map((r) => (
                <tr
                  key={`${r.date}-${r.seq}`}
                  onClick={() => openTradeJournal(kind, { runId, pid: r.pid ?? null, date: r.date })}
                  className="cursor-pointer border-b border-line/60 hover:bg-panel-2"
                  title="Open this day in the Journal tab"
                >
                  <td className="px-4 py-1.5 whitespace-nowrap text-muted tabular-nums">{shortDate(r.date)}</td>
                  <td className="px-2 py-1.5 whitespace-nowrap text-muted">{r.kind === 'decision' ? r.reason : r.kind}</td>
                  <td className="w-full max-w-0 px-2 py-1.5">
                    <div className="truncate font-mono text-fg" title={r.contract ?? r.symbol ?? ''}>
                      {[r.action, r.contract ?? r.symbol, r.reason && r.kind !== 'interest' ? `· ${r.reason}` : ''].filter(Boolean).join(' ')}
                    </div>
                    {r.rule && <div className="truncate text-faint" title={r.rule}>{r.rule}</div>}
                  </td>
                  <td className={cx('px-2 py-1.5 text-right whitespace-nowrap tabular-nums', signClass(r.cash_delta))}>{smoney(r.cash_delta, 2)}</td>
                  <td className={cx('px-4 py-1.5 text-right font-medium whitespace-nowrap tabular-nums', signClass(r.amount))}>{smoney(r.amount, 2)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="flex items-center gap-2 px-4 py-2 text-xs text-faint">
            {data.total > data.rows.length ? `${data.rows.length} of ${data.total.toLocaleString()} rows shown` : `${data.total.toLocaleString()} rows`} · Σ in this
            bar {smoney(data.amount + (data.end?.amount ?? 0), 2)} · click a row to open its day in the Journal
          </div>
        </div>
      )}
    </div>
  )
}
