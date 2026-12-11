import { useEffect, useMemo, useRef, useState } from 'react'
import { api } from '../api'
import { useStore } from '../store'
import { kmoney, longDate, money, num, pct, shortDate, spct } from '../lib/format'
import type { EventKind, Preview as PreviewT, PreviewOk, RegimeSnapshot } from '../types'
import { axisStyle, baseOption, EChart, useIsPhone, usePalette, type ChartOption } from './EChart'
import { esc } from './anatomy/kit'
import { DateInput } from './builder/Steps'
import { Banner, Card, cx, Icon, Skeleton, Spinner, Tile } from './ui'

function usePreview() {
  const config = useStore((s) => s.config)
  const ticker = useStore((s) => s.ticker)
  const asOf = useStore((s) => s.asOf)
  const [data, setData] = useState<PreviewT | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const ctl = useRef<AbortController | null>(null)
  // don't wait for the ticker info (a first load takes ~15 s): the preview endpoint loads the chain itself, so the
  // first visit shows a trade as soon as the server has one; the ticker info refines it (range, snapshot) later
  const ready = !!config
  const key = ready ? JSON.stringify([config, asOf, ticker?.ticker === config?.ticker ? ticker?.snapshot : null]) : null
  const first = useRef(true)

  useEffect(() => {
    if (!key || !config) return
    setLoading(true)
    const t = setTimeout(() => {
      ctl.current?.abort()
      const c = new AbortController()
      ctl.current = c
      api
        .preview(config, asOf, c.signal)
        .then((p) => {
          if (c.signal.aborted) return
          setData(p)
          setError(null)
          setLoading(false)
        })
        .catch((e: Error) => {
          if (e.name === 'AbortError') return
          setError(e.message)
          setLoading(false)
        })
    }, first.current ? 0 : 350)
    first.current = false
    return () => clearTimeout(t)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key])

  return { data, loading, error, ready }
}

export function PreviewCard() {
  const { data, loading, error, ready } = usePreview()
  const config = useStore((s) => s.config)
  const ticker = useStore((s) => s.ticker)
  const meta = useStore((s) => s.meta)
  const asOf = useStore((s) => s.asOf)
  const setAsOf = useStore((s) => s.setAsOf)
  const lo = ticker?.options_start ?? meta?.options_start
  const hi = ticker?.last_date

  return (
    <Card className="overflow-hidden">
      <div className="flex flex-wrap items-end justify-between gap-x-3 gap-y-2 border-b border-line px-4 py-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <h2 className="text-sm font-semibold text-fg">Trade preview</h2>
            {loading && data && <Spinner className="size-3.5 text-accent" />}
          </div>
          <p className="text-xs text-faint">What these settings would open at that session’s close</p>
        </div>
        <div className="flex items-end gap-2">
          <div className="w-40">
            <DateInput label="As of" value={asOf ?? hi ?? ''} min={lo} max={hi} onChange={(v) => setAsOf(v)} />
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
      <div className={cx('flex flex-col gap-3 p-4 transition-opacity duration-200', loading && data && 'opacity-60')}>
        {ticker?.note && ticker.ticker === config?.ticker && (
          <Banner tone="info">
            <span className="font-medium text-fg">{ticker.ticker}:</span> {ticker.note}
          </Banner>
        )}
        {!error && data && ready && data.regime && config && (
          <RegimeChips r={data.regime} ticker={config.ticker} />
        )}
        {error ? (
          <Banner tone="error">Preview failed: {error}</Banner>
        ) : !data || !ready ? (
          <PreviewSkeleton />
        ) : data.ok ? (
          <PreviewBody p={data} ticker={config?.ticker ?? ''} sizedAt={`at ${kmoney(config?.capital)}`} />
        ) : (
          <Banner>
            <div className="font-medium">No trade on {longDate(data.date)}</div>
            <div className="text-muted">{data.reason}</div>
          </Banner>
        )}
      </div>
    </Card>
  )
}

type ChipTone = 'block' | 'good' | 'warn' | 'plain'

function RChip({ label, value, sub, tone = 'plain', title }: { label: string; value: string; sub?: string; tone?: ChipTone; title?: string }) {
  return (
    <span
      title={title}
      className={cx(
        'inline-flex min-h-8 max-w-full items-center gap-1.5 rounded-full border px-2.5 text-xs whitespace-nowrap',
        tone === 'block'
          ? 'border-neg/60 bg-neg-soft text-fg ring-1 ring-neg/30'
          : tone === 'good'
            ? 'border-pos/40 bg-pos-soft text-fg'
            : tone === 'warn'
              ? 'border-warn/40 bg-warn/10 text-fg'
              : 'border-line bg-panel-2 text-fg',
      )}
    >
      {tone === 'block' && <Icon name="stop" className="size-3 shrink-0 text-neg" />}
      <span className="text-faint">{label}</span>
      <span className="font-semibold tabular-nums">{value}</span>
      {sub && <span className="min-w-0 truncate text-muted tabular-nums">{sub}</span>}
    </span>
  )
}

const ordinal = (n: number) => {
  const r = Math.round(n)
  const s = r % 100 >= 11 && r % 100 <= 13 ? 'th' : ['th', 'st', 'nd', 'rd'][r % 10] ?? 'th'
  return `${r}${s}`
}

/** The preview session's regime as chips; a chip whose guard rail would block today's entry is highlighted. */
export function RegimeChips({ r, ticker }: { r: RegimeSnapshot; ticker: string }) {
  const blocked = new Set(r.blocks.map((b) => b.field))
  const evBlocked = (k: EventKind) => r.blocks.some((b) => b.field === 'events' && b.reason.includes(k))
  return (
    <div className="flex flex-col gap-1.5" aria-label="Market regime">
      <div className="flex items-center justify-between gap-2">
        <div className="text-[11px] font-semibold tracking-wider text-faint uppercase">
          Market regime · {shortDate(r.date)}
        </div>
        {r.blocks.length > 0 ? (
          <span className="text-xs font-medium text-neg">
            {r.blocks.length} guard rail{r.blocks.length === 1 ? '' : 's'} block this entry
          </span>
        ) : null}
      </div>
      <div className="flex flex-wrap gap-1.5">
        <RChip
          label="VIX"
          value={num(r.vix)}
          sub={r.vix_pct !== null ? `${ordinal(r.vix_pct)} pct` : undefined}
          tone={blocked.has('vix') || blocked.has('vix_pct') ? 'block' : (r.vix ?? 0) >= 30 ? 'warn' : 'plain'}
          title="VIX close and its 1-year percentile"
        />
        <RChip
          label="Term"
          value={r.contango === null ? '—' : r.contango ? 'Contango' : 'Backwardation'}
          sub={r.vix_term !== null ? `VIX/VIX3M ${num(r.vix_term)}` : undefined}
          tone={blocked.has('contango') ? 'block' : r.contango === false ? 'warn' : r.contango ? 'good' : 'plain'}
          title="VIX vs VIX3M: contango = VIX below VIX3M"
        />
        <RChip
          label={`${ticker} IV rank`}
          value={r.iv_rank === null ? 'n/a' : num(r.iv_rank, 0)}
          sub={r.iv30 !== null ? `IV30 ${pct(r.iv30, 0)}` : undefined}
          tone={blocked.has('iv_rank') ? 'block' : 'plain'}
          title="252-session IV rank (0-100) of the underlying's 30-day IV"
        />
        {(['FOMC', 'CPI', 'NFP'] as EventKind[]).map((k) => {
          const e = r.events[k]
          return (
            <RChip
              key={k}
              label={k}
              value={e ? `${e.days}d` : '—'}
              sub={e ? `${shortDate(e.date)} · ${e.sessions} sess.` : undefined}
              tone={evBlocked(k) ? 'block' : e && e.sessions <= 2 ? 'warn' : 'plain'}
              title={e ? `Next ${k}: ${e.date} (${e.sessions} sessions, ${e.days} days)` : `No ${k} date ahead`}
            />
          )
        })}
      </div>
      {r.blocks.length > 0 && (
        <ul className="text-xs text-neg">
          {r.blocks.map((b) => (
            <li key={b.field}>
              Blocked: {b.reason}
              {b.field === 'events' && r.expiration_approx ? ' (expiry estimated from target DTE)' : ''}
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

export function PreviewSkeleton() {
  return (
    <div className="grid gap-4 xl:grid-cols-2">
      <div className="flex flex-col gap-3">
        <Skeleton className="h-4 w-2/3" />
        <Skeleton className="h-12" />
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
          {Array.from({ length: 6 }, (_, i) => (
            <Skeleton key={i} className="h-[66px]" />
          ))}
        </div>
      </div>
      <Skeleton className="h-[240px]" />
    </div>
  )
}

/** Legs, key numbers and payoff of one previewed trade. `sizedAt` finishes "N contracts …". */
export function PreviewBody({ p, ticker, sizedAt }: { p: PreviewOk; ticker: string; sizedAt: string }) {
  const credit = p.credit
  const isCredit = credit >= 0
  const be = p.breakevens
  return (
    <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
      <div className="flex min-w-0 flex-col gap-3">
        <div className="flex flex-wrap items-baseline gap-x-2 text-sm">
          <span className="font-semibold text-fg">{ticker}</span>
          <span className="text-fg tabular-nums">{num(p.spot)}</span>
          <span className="text-faint">·</span>
          <span className="text-muted">{longDate(p.date)}</span>
          <span className="text-faint">→</span>
          <span className="text-muted">
            expires <span className="text-fg">{longDate(p.expiration)}</span> ({p.dte} DTE)
          </span>
        </div>

        {p.pricing_note && (
          <p
            className={cx(
              'rounded-lg border px-3 py-2 text-xs leading-relaxed',
              p.r_box != null ? 'border-accent/40 bg-accent-soft text-fg' : 'border-warn/40 bg-panel-2 text-muted',
            )}
          >
            {p.pricing_note}
          </p>
        )}

        <ul className="flex flex-col gap-1.5">
          {p.legs.map((l) => (
            <li
              key={l.contract}
              className="flex flex-wrap items-center gap-x-3 gap-y-0.5 rounded-lg border border-line bg-panel-2 px-3 py-2"
            >
              <span
                className={cx(
                  'min-w-11 rounded px-1.5 py-0.5 text-center text-[10px] font-bold tracking-wider',
                  l.side < 0 ? 'bg-neg-soft text-neg' : 'bg-pos-soft text-pos',
                )}
              >
                {l.side < 0 ? 'SELL' : 'BUY'}
                {Math.abs(l.side) > 1 ? ` ×${Math.abs(l.side)}` : ''}
              </span>
              <span className="font-semibold text-fg tabular-nums">
                {num(l.strike, l.strike % 1 ? 1 : 0)} {l.kind === 'P' ? 'Put' : 'Call'}
              </span>
              <span className="text-fg tabular-nums">@ {num(l.price)}</span>
              {l.close != null && (
                <span className="text-xs text-faint tabular-nums" title="the leg's market close; the fill is modeled">
                  close {num(l.close)}
                </span>
              )}
              <span className="ml-auto flex gap-3 text-xs text-muted tabular-nums">
                <span>Δ {l.delta > 0 ? '+' : ''}{num(l.delta)}</span>
                <span>IV {pct(l.iv, 0)}</span>
                <span>vol {l.volume.toLocaleString('en-US')}</span>
              </span>
              <span className="basis-full font-mono text-[11px] text-faint">{l.contract}</span>
            </li>
          ))}
        </ul>

        <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
          <Tile
            label={isCredit ? 'Net credit' : 'Net debit'}
            value={money(Math.abs(credit) * 100)}
            sub={`${num(Math.abs(credit))} per share`}
            tone={isCredit ? 'pos' : 'neg'}
          />
          <Tile
            label="Max profit"
            value={p.max_profit === null ? 'Unlimited' : money(p.max_profit)}
            sub="per contract"
            tone="pos"
          />
          <Tile
            label="Max loss"
            value={p.max_loss === null ? 'Unlimited' : money(-Math.abs(p.max_loss))}
            sub="per contract"
            tone="neg"
          />
          <Tile
            label={be.length > 1 ? 'Breakevens' : 'Breakeven'}
            value={be.length ? be.map((b) => num(b, be.length > 1 && b >= 100 ? 0 : 1)).join(' / ') : '—'}
            sub={be.length === 1 ? `${spct(be[0] / p.spot - 1, 1)} from spot` : be.length ? 'at expiry' : ''}
          />
          <Tile label="Prob. of profit" value={pct(p.pop, 0)} sub="lognormal at IV" />
          <Tile
            label="Margin"
            value={money(p.margin_per_contract)}
            sub={`${p.contracts_at_start} contract${p.contracts_at_start === 1 ? '' : 's'} ${sizedAt}`}
          />
        </div>
      </div>
      <PayoffChart p={p} />
    </div>
  )
}

function PayoffChart({ p }: { p: PreviewOk }) {
  const pal = usePalette()
  const phone = useIsPhone()
  const option = useMemo<ChartOption>(() => {
    const exp = p.payoff.spot.map((s, i) => [s, p.payoff.expiry[i]])
    const today = p.payoff.spot.map((s, i) => [s, p.payoff.today[i]])
    const xs = p.payoff.spot
    const split = splitAtZero(exp as [number, number][])
    const b = baseOption(pal, phone)
    return {
      ...b,
      grid: { ...b.grid, top: 36 },
      legend: { ...b.legend, data: ['At expiry', 'Today'] },
      tooltip: {
        ...b.tooltip,
        formatter: (all: { value: [number, number]; seriesName: string; color: string }[]) => {
          const ps = all.filter((x) => x.seriesName === 'At expiry' || x.seriesName === 'Today')
          const s = ps[0]?.value[0]
          return (
            `<div style="font-weight:600;margin-bottom:2px">Spot ${num(s)} <span style="opacity:.6">(${spct(s / p.spot - 1, 1)})</span></div>` +
            ps
              .map(
                (x) =>
                  `<div>${esc(x.seriesName)}: <b style="color:${x.value[1] >= 0 ? pal.pos : pal.neg}">${money(x.value[1])}</b></div>`,
              )
              .join('')
          )
        },
      },
      xAxis: {
        type: 'value',
        min: xs[0],
        max: xs[xs.length - 1],
        ...axisStyle(pal),
        splitLine: { show: false },
        axisLabel: { color: pal.faint, hideOverlap: true, formatter: (v: number) => num(v, 0) },
      },
      yAxis: {
        type: 'value',
        ...axisStyle(pal, phone),
        axisLabel: { color: pal.faint, formatter: (v: number) => kmoney(v) },
      },
      series: [
        {
          name: 'At expiry',
          type: 'line',
          data: exp,
          showSymbol: false,
          lineStyle: { width: 0, opacity: 0 },
          itemStyle: { color: pal.pos },
          z: 1,
          markLine: {
            symbol: 'none',
            silent: true,
            animation: false,
            data: [
              {
                xAxis: p.spot,
                lineStyle: { color: pal.accent, type: 'solid', width: 1.2 },
                label: { formatter: 'Spot', color: pal.accent, position: 'end', fontSize: 10 },
              },
              ...p.breakevens.map((x) => ({
                xAxis: x,
                lineStyle: { color: pal.warn, type: 'dashed', width: 1 },
                label: { formatter: `BE ${num(x, 1)}`, color: pal.warn, position: 'insideStartTop', fontSize: 10 },
              })),
              { yAxis: 0, lineStyle: { color: pal.faint, type: 'solid', width: 0.8 }, label: { show: false } },
            ],
          },
        },
        ...(['pos', 'neg'] as const).map((side) => ({
          name: side,
          type: 'line',
          data: split[side],
          showSymbol: false,
          silent: true,
          tooltip: { show: false },
          connectNulls: false,
          lineStyle: { width: 2, color: pal[side] },
          areaStyle: { color: pal[side], opacity: 0.1 },
          z: 3,
        })),
        {
          name: 'Today',
          type: 'line',
          data: today,
          showSymbol: false,
          lineStyle: { width: 1.4, type: 'dashed', color: pal.muted },
          itemStyle: { color: pal.muted },
        },
      ],
    }
  }, [p, pal, phone])
  return (
    <div className="min-w-0">
      <div className="mb-1 text-xs font-medium text-muted">P&amp;L per contract</div>
      <EChart option={option} height={phone ? 220 : 260} />
    </div>
  )
}

/** Split a curve into its profit and loss parts, adding the zero crossings so the two meet. */
function splitAtZero(pts: [number, number][]) {
  const pos: ([number, number] | [number, null])[] = []
  const neg: ([number, number] | [number, null])[] = []
  pts.forEach(([x, y], i) => {
    if (i > 0) {
      const [x0, y0] = pts[i - 1]
      if ((y0 > 0 && y < 0) || (y0 < 0 && y > 0)) {
        const xc = x0 + ((0 - y0) * (x - x0)) / (y - y0)
        pos.push([xc, 0])
        neg.push([xc, 0])
      }
    }
    pos.push(y >= 0 ? [x, y] : [x, null])
    neg.push(y <= 0 ? [x, y] : [x, null])
  })
  return { pos, neg }
}
