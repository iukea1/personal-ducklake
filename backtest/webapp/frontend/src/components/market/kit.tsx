/* Shared building blocks for the Market tabs (components/market/tabs/<Tab>.tsx). All numbers arrive computed from
   the API (DuckDB); these only fetch, slice and draw them.

   How a tab uses them (see tabs/Volatility.tsx for a full example):

     export interface MyTabData extends TabMeta { panelA: {...} }           // the tab's payload type, in the tab file
     export default function MyTab() {
       const q = useMarketTab<MyTabData>('mytab')                           // GET /api/market/mytab, once per session
       return (
         <TabBody q={q} skeleton={3}>                                        // loading skeleton, error + retry
           {(m) => (
             <>
               <SectionTitle id="mk-a" title="..." sub="..." />
               <div className="grid gap-4 lg:grid-cols-2">
                 <ChartCard title="..." sub="..." range={[r, setR]} option={opt} />   // card + range selector + EChart
                 <Panel title="..." sub="..." about={<>source, definitions</>}>        // section card + about note
                   <SortTable rows={...} cols={[...]} initialSort="r1m" />           // sortable table
                 </Panel>
               </div>
               <div className="grid grid-cols-2 gap-3 md:grid-cols-4"><StatTile label value sub spark /></div>
               <PlannedPanel title="..." what="..." />                       // the placeholder for a panel to come
             </>
           )}
         </TabBody>
       )
     }

   Pieces: useMarketTab / TabBody (data), Panel / ChartCard / PlannedPanel / AboutNote (cards), StatTile / MiniStat /
   Spark / RangeStrip (small displays), SortTable (tables), RangeSel / useRange / rangeStart / firstIndex / pairs /
   timeAxes / chartBase / line / tipFmt / signedAreas / bwArea / sourceSeams (charts), heatBg (heat cells).
   Honesty: pass pid="<id in the tab module's PANELS>" to Panel / ChartCard / CboePcPanel / SectionTitle and it draws
   the study-verdict and freshness chips (PanelBadges) from the payload's `panels` (optlab/market_panels.py). */
import { createContext, type CSSProperties, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'
import { axisStyle, baseOption, type ChartOption, EChart, type Palette, useIsPhone, usePalette as usePaletteKit } from '../EChart'
import { Banner, Button, Card, CardHeader, cx, Segmented as SegmentedKit, Skeleton } from '../ui'
import { esc } from '../anatomy/kit'
import { type MarketTabId, type PanelInfo, type PanelSource, type PanelVerdict, type TabMeta, useMarketTabs } from './tabStore'

export type { MarketTabId, PanelInfo, PanelSource, TabMeta }

export type RangeKey = '3M' | '1Y' | '5Y' | 'Max'
export const RANGES: RangeKey[] = ['3M', '1Y', '5Y', 'Max']
const MONTHS: Record<RangeKey, number | null> = { '3M': 3, '1Y': 12, '5Y': 60, Max: null }

/** First date of a range ending at `asOf` (YYYY-MM-DD), or null for Max. */
export function rangeStart(asOf: string, r: RangeKey): string | null {
  const m = MONTHS[r]
  if (m === null) return null
  const [y, mo, d] = asOf.split('-').map(Number)
  const t = new Date(Date.UTC(y, mo - 1 - m, d))
  return t.toISOString().slice(0, 10)
}

/** Index of the first date >= start (dates are sorted YYYY-MM-DD strings). */
export function firstIndex(dates: string[], start: string | null): number {
  if (!start) return 0
  let lo = 0
  let hi = dates.length
  while (lo < hi) {
    const mid = (lo + hi) >> 1
    if (dates[mid] < start) lo = mid + 1
    else hi = mid
  }
  return lo
}

/** [date, value] pairs from index i0, scaled; nulls kept so lines break at gaps. */
export function pairs(dates: string[], vals: (number | null)[], i0: number, scale = 1): [string, number | null][] {
  const out: [string, number | null][] = []
  for (let i = i0; i < dates.length; i++) {
    const v = vals[i]
    out.push([dates[i], v === null || v === undefined ? null : v * scale])
  }
  return out
}

export function useRange(initial: RangeKey = '1Y') {
  return useState<RangeKey>(initial)
}

export function RangeSel({
  value,
  onChange,
  options = RANGES,
}: {
  value: RangeKey
  onChange: (r: RangeKey) => void
  options?: RangeKey[]
}) {
  return (
    <div role="radiogroup" aria-label="Chart range" className="flex rounded-lg border border-line bg-panel-2 p-0.5">
      {options.map((o) => (
        <button
          key={o}
          type="button"
          role="radio"
          aria-checked={value === o}
          onClick={() => onChange(o)}
          className={cx(
            'min-h-9 min-w-10 rounded-md px-2 text-xs transition-colors duration-150 sm:min-h-7',
            value === o ? 'bg-raised font-medium text-fg shadow-sm ring-1 ring-line-strong' : 'text-muted hover:text-fg',
          )}
        >
          {o}
        </button>
      ))}
    </div>
  )
}

export interface BwEpisode {
  start: string
  end: string
  sessions: number
  peak: number
}

/** Shaded VIX-backwardation episodes (VIX >= VIX3M) inside the visible range, as an ECharts markArea. */
export function bwArea(m: { backwardation: BwEpisode[] }, start: string | null, p: Palette) {
  const eps = m.backwardation.filter((e) => !start || e.end >= start)
  return {
    silent: true,
    itemStyle: { color: p.neg, opacity: 0.1 },
    data: eps.map((e) => [
      { xAxis: start && e.start < start ? start : e.start },
      { xAxis: nextDay(e.end) },
    ]),
  }
}

function nextDay(d: string) {
  const t = new Date(`${d}T00:00:00Z`)
  t.setUTCDate(t.getUTCDate() + 1)
  return t.toISOString().slice(0, 10)
}

const fmtAxisDate = (v: number) => {
  const t = new Date(v)
  const m = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'][t.getUTCMonth()]
  return t.getUTCMonth() === 0 ? String(t.getUTCFullYear()) : `${m} '${String(t.getUTCFullYear()).slice(2)}`
}

/** A time x-axis and a value y-axis, styled like the rest of the app. */
export function timeAxes(p: Palette, phone: boolean, yFmt: (v: number) => string, extra: Record<string, unknown> = {}) {
  return {
    xAxis: { type: 'time', ...axisStyle(p, phone), splitLine: { show: false }, axisLabel: { color: p.faint, hideOverlap: true, formatter: fmtAxisDate } },
    yAxis: { type: 'value', scale: true, ...axisStyle(p, phone), axisLabel: { color: p.faint, formatter: yFmt }, ...extra },
  }
}

/** baseOption with a value formatter that tolerates [x, y] pairs. */
export function chartBase(p: Palette, phone: boolean, fmt: (v: number) => string) {
  const b = baseOption(p, phone)
  return {
    ...b,
    tooltip: {
      ...b.tooltip,
      valueFormatter: (v: unknown) => {
        const x = Array.isArray(v) ? v[1] : v
        return typeof x === 'number' && Number.isFinite(x) ? fmt(x) : '—'
      },
    },
  }
}

export function line(name: string, data: unknown[], color: string, extra: Record<string, unknown> = {}) {
  return {
    name,
    type: 'line',
    data,
    showSymbol: false,
    sampling: 'lttb',
    connectNulls: false,
    lineStyle: { width: 1.6, color },
    itemStyle: { color },
    emphasis: { disabled: true },
    ...extra,
  }
}

/* ------------------------------------------------------------------------------------- small displays */

/** Inline SVG sparkline (no axes); the last point gets a dot. */
export function Spark({ values, className, color = 'var(--accent)' }: { values: (number | null)[]; className?: string; color?: string }) {
  const v = values.filter((x): x is number => typeof x === 'number' && Number.isFinite(x))
  if (v.length < 2) return <div className={className} />
  const lo = Math.min(...v)
  const hi = Math.max(...v)
  const w = 100
  const h = 28
  const y = (x: number) => (hi === lo ? h / 2 : h - 2 - ((x - lo) / (hi - lo)) * (h - 4))
  const pts = v.map((x, i) => `${((i / (v.length - 1)) * w).toFixed(2)},${y(x).toFixed(2)}`)
  return (
    <svg viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="none" className={className} aria-hidden="true">
      <polyline points={pts.join(' ')} fill="none" stroke={color} strokeWidth={1.5} vectorEffect="non-scaling-stroke" strokeLinejoin="round" />
      <circle cx={w} cy={y(v[v.length - 1])} r={2.2} fill={color} />
    </svg>
  )
}

/** Diverging background for a signed return: green above 0, red below, intensity by |x| / scale (capped). */
export function heatBg(x: number | null | undefined, scale: number): string | undefined {
  if (typeof x !== 'number' || !Number.isFinite(x) || scale <= 0) return undefined
  const a = Math.min(Math.abs(x) / scale, 1) * 42
  if (a < 3) return undefined
  return `color-mix(in srgb, var(${x > 0 ? '--pos' : '--neg'}) ${a.toFixed(0)}%, transparent)`
}

/** Where today's value sits in its 1-year range: track min..max, median tick, dot at the last value. */
export function RangeStrip({
  label,
  value,
  last,
  pct,
  lo,
  med,
  hi,
  hint,
}: {
  label: ReactNode
  value: ReactNode
  last: number
  pct: number
  lo: number
  med: number
  hi: number
  hint?: ReactNode
}) {
  const pos = (x: number) => `${Math.min(100, Math.max(0, hi === lo ? 50 : ((x - lo) / (hi - lo)) * 100))}%`
  const fmt = (x: number) => (Math.abs(x) >= 100 ? x.toFixed(0) : Math.abs(x) >= 10 ? x.toFixed(1) : x.toFixed(2))
  const high = pct >= 0.8
  return (
    <div className="min-w-0">
      <div className="flex items-baseline justify-between gap-2">
        <div className="min-w-0 truncate text-[13px] text-fg">
          {label}
          {hint && <span className="ml-1.5 text-xs text-faint">{hint}</span>}
        </div>
        <div className="shrink-0 text-[13px] font-semibold text-fg tabular-nums">{value}</div>
      </div>
      <div className="relative mt-1.5 h-2 rounded-full bg-raised">
        <div className="absolute inset-y-0 left-0 rounded-full bg-accent-soft" style={{ width: pos(last) }} />
        <div className="absolute top-[-2px] h-3 w-px bg-line-strong" style={{ left: pos(med) }} title={`1Y median ${fmt(med)}`} />
        <div
          className={cx('absolute top-1/2 size-3 -translate-x-1/2 -translate-y-1/2 rounded-full ring-2 ring-panel', high ? 'bg-warn' : 'bg-accent')}
          style={{ left: pos(last) }}
        />
      </div>
      <div className="mt-1 flex justify-between text-[11px] text-faint tabular-nums">
        <span>{fmt(lo)}</span>
        <span className={cx(high && 'text-warn')}>{Math.round(pct * 100)}th pct of 1Y</span>
        <span>{fmt(hi)}</span>
      </div>
    </div>
  )
}

/** A section heading. pid: badges for a section whose content is tiles rather than a Panel (e.g. Today's regime). */
export function SectionTitle({ id, title, sub, pid }: { id: string; title: string; sub?: ReactNode; pid?: string }) {
  const info = usePanelInfo(pid)
  return (
    <div id={id} className="scroll-mt-32 pt-2 sm:scroll-mt-20">
      <h2 className="text-base font-semibold tracking-tight text-fg">{title}</h2>
      {sub && <p className="mt-0.5 text-xs text-muted">{sub}</p>}
      {info && (
        <>
          <PanelBadges info={info} className="mt-1" />
          <AboutNote className="mt-1">
            <PanelProvenance info={info} />
          </AboutNote>
        </>
      )}
    </div>
  )
}

/* ------------------------------------------------------------------------------------- chart helpers (multi-axis) */

/** Axis tooltip for charts whose series use different units: one formatter per series index. */
export function tipFmt(fmts: ((v: number) => string)[], skip: number[] = []) {
  return (params: unknown) => {
    const ps = ((Array.isArray(params) ? params : [params]) as { seriesIndex: number }[]).filter(
      (x) => !skip.includes(x.seriesIndex),
    ) as { seriesIndex: number; seriesName: string; value: unknown; marker: string; axisValueLabel?: string; axisValue?: number }[]
    if (!ps.length) return ''
    const d = ps[0].value as [string, number | null]
    const rows = ps.map((x) => {
      const v = (x.value as [string, number | null])[1]
      const f = fmts[x.seriesIndex] ?? fmts[0]
      return `<div style="display:flex;justify-content:space-between;gap:16px">${x.marker}${esc(x.seriesName)}<b style="margin-left:auto">${typeof v === 'number' ? f(v) : '—'}</b></div>`
    })
    return `<div style="font-size:11px;opacity:.7;margin-bottom:2px">${d?.[0] ?? ''}</div>${rows.join('')}`
  }
}

/** A signed series: its line (in `up`), a fill above zero in `up` and a fill below zero in `down`, on axis pair
 *  `ax`. All three share one name (one legend entry); tooltips skip the two fill series. */
export function signedAreas(name: string, data: [string, number | null][], up: string, down: string, ax: number) {
  const part = (f: (v: number) => number) => data.map(([d, v]) => [d, v === null ? null : f(v)] as [string, number | null])
  const fill = (d: unknown[], color: string, opacity: number) =>
    line(name, d, color, { xAxisIndex: ax, yAxisIndex: ax, areaStyle: { color, opacity }, lineStyle: { width: 0, color }, silent: true })
  return [
    line(name, data, up, {
      xAxisIndex: ax, yAxisIndex: ax, lineStyle: { width: 1.2, color: up },
      markLine: { silent: true, symbol: 'none', data: [{ yAxis: 0 }], lineStyle: { color: 'rgba(128,128,128,.55)', type: 'solid' }, label: { show: false } },
    }),
    fill(part((v) => Math.max(v, 0)), up, 0.22),
    fill(part((v) => Math.min(v, 0)), down, 0.4),
  ]
}

/** Category-axis style for bar charts (histograms etc.). */
export function catAxis(p: Palette, phone: boolean, data: string[], extra: Record<string, unknown> = {}) {
  return { type: 'category', data, ...axisStyle(p, phone), splitLine: { show: false }, ...extra }
}

/* ------------------------------------------------------------------------------------- data: one fetch per tab */

/** The tab's payload from GET /api/market/<tab>: fetched the first time any component asks, then shared. */
export function useMarketTab<T extends TabMeta>(tab: MarketTabId) {
  const entry = useMarketTabs((s) => s.tabs[tab])
  const load = useMarketTabs((s) => s.load)
  useEffect(() => {
    const e = useMarketTabs.getState().tabs[tab]
    if (!e || (!e.data && !e.loading && !e.error)) void load(tab)
  }, [tab, load, entry])
  return {
    data: (entry?.data as T | null) ?? null,
    loading: entry?.loading ?? true,
    error: entry?.error ?? null,
    reload: () => load(tab),
  }
}

/** Loading skeleton, error with retry, then children(data). A failed refresh keeps the old data with a banner. */
export function TabBody<T extends TabMeta>({
  q,
  skeleton = 2,
  children,
}: {
  q: ReturnType<typeof useMarketTab<T>>
  skeleton?: number
  children: (m: T) => ReactNode
}) {
  if (!q.data) {
    return q.error ? (
      <div className="flex flex-col items-start gap-3">
        <Banner tone="error">Could not load this tab: {q.error}</Banner>
        <Button onClick={() => void q.reload()}>Retry</Button>
      </div>
    ) : (
      <div className="flex flex-col gap-4" aria-busy="true">
        {Array.from({ length: skeleton }, (_, i) => (
          <Skeleton key={i} className={i === 0 ? 'h-40' : 'h-72'} />
        ))}
        <div className="text-xs text-faint">Computing in DuckDB on the lake…</div>
      </div>
    )
  }
  return (
    <PanelMetaCtx.Provider value={q.data.panels ?? {}}>
      {q.error && <Banner tone="warn">Refresh failed: {q.error}. Showing the data as of {q.data.as_of}.</Banner>}
      {children(q.data)}
    </PanelMetaCtx.Provider>
  )
}

/* ------------------------------------------------------------------------------------- cards */

/** "About this data": a small muted note (sources, definitions, caveats). Inline in a Panel, or as its own card. */
export function AboutNote({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <details className={cx('group text-xs text-muted', className)}>
      <summary className="inline-flex min-h-9 cursor-pointer list-none items-center gap-1 text-faint select-none hover:text-fg sm:min-h-7">
        <span className="transition-transform duration-150 group-open:rotate-90" aria-hidden="true">
          ▸
        </span>
        About this data
      </summary>
      <div className="mt-1 space-y-1 leading-relaxed">{children}</div>
    </details>
  )
}

/** The section card: title, subtitle, optional controls on the right, body, optional "about this data" note. */
export function Panel({
  title,
  sub,
  right,
  about,
  className,
  children,
  id,
  pid,
}: {
  title: ReactNode
  sub?: ReactNode
  right?: ReactNode
  about?: ReactNode
  className?: string
  children: ReactNode
  id?: string
  /** panel id in the tab module's PANELS (optlab/market_panels.py): draws the freshness and study-verdict badges */
  pid?: string
}) {
  const info = usePanelInfo(pid)
  return (
    <Card className={cx('min-w-0', className)}>
      <div id={id} className="scroll-mt-32 sm:scroll-mt-20">
        <CardHeader title={title} sub={sub} right={right} />
        {info && <PanelBadges info={info} className="px-4 pb-2" />}
        {children}
        {(about || info) && (
          <AboutNote className="px-4 pb-3">
            {about}
            {info && <PanelProvenance info={info} />}
          </AboutNote>
        )}
      </div>
    </Card>
  )
}

/** A Panel holding one EChart, with an optional range selector (pass [value, setter] from useRange). */
export function ChartCard({
  title,
  sub,
  option,
  range,
  ranges,
  right,
  height = [240, 300],
  about,
  className,
  pid,
}: {
  title: ReactNode
  sub?: ReactNode
  option: ChartOption
  range?: [RangeKey, (r: RangeKey) => void]
  ranges?: RangeKey[]
  right?: ReactNode
  /** [phone, desktop] heights in px */
  height?: [number, number]
  about?: ReactNode
  className?: string
  pid?: string
}) {
  const phone = useIsPhone()
  return (
    <Panel
      title={title}
      sub={sub}
      className={className}
      about={about}
      pid={pid}
      right={
        range || right ? (
          <div className="flex flex-wrap items-center gap-2">
            {right}
            {range && <RangeSel value={range[0]} onChange={range[1]} options={ranges} />}
          </div>
        ) : undefined
      }
    >
      <div className="px-2 pb-3">
        <EChart option={option} height={phone ? height[0] : height[1]} />
      </div>
    </Panel>
  )
}

/** Placeholder for a panel a later change will build: keeps the tab's layout honest about what is coming. */
export function PlannedPanel({ title, what, className }: { title: ReactNode; what: ReactNode; className?: string }) {
  return (
    <section
      className={cx('min-w-0 rounded-xl border border-dashed border-line-strong/70 bg-panel/40 px-4 py-4', className)}
      aria-label={`${typeof title === 'string' ? title : 'Panel'} (coming soon)`}
    >
      <div className="flex items-center gap-2">
        <h3 className="text-sm font-semibold text-muted">{title}</h3>
        <span className="rounded-full border border-line bg-panel-2 px-2 py-0.5 text-[10px] font-medium tracking-wide text-faint uppercase">
          Coming soon
        </span>
      </div>
      <p className="mt-1 text-xs text-faint">{what}</p>
    </section>
  )
}

/* ------------------------------------------------------------------------------------- tiles */

/** A summary tile: label, big value, a sub line and an optional sparkline. */
export function StatTile({
  label,
  value,
  sub,
  spark,
  color,
  href,
}: {
  label: ReactNode
  value: ReactNode
  sub?: ReactNode
  spark?: (number | null)[]
  color?: string
  href?: string
}) {
  const body = (
    <>
      <div className="truncate text-[11px] font-medium tracking-wide text-faint uppercase">{label}</div>
      <div className="mt-0.5 truncate text-lg leading-tight font-semibold text-fg tabular-nums">{value}</div>
      {sub !== undefined && <div className="mt-0.5 line-clamp-2 min-h-8 text-xs text-muted">{sub}</div>}
      {spark && <Spark values={spark} className="mt-1.5 h-7 w-full" color={color} />}
    </>
  )
  const cls = 'flex min-w-0 flex-col rounded-lg border border-line bg-panel px-3 pt-2.5 pb-2'
  return href ? (
    <a href={href} className={cx(cls, 'transition-colors hover:border-line-strong')}>
      {body}
    </a>
  ) : (
    <div className={cls}>{body}</div>
  )
}

/** A compact inline stat (label over value), optionally with a color dot. */
export function MiniStat({ label, value, dot, sub }: { label: ReactNode; value: ReactNode; dot?: string; sub?: ReactNode }) {
  return (
    <div className="min-w-0 rounded-lg border border-line bg-panel-2 px-2.5 py-2">
      <div className="flex items-center gap-1.5 truncate text-[11px] font-medium tracking-wide text-faint uppercase">
        {dot && <span className="inline-block size-2 shrink-0 rounded-full" style={{ background: dot }} aria-hidden="true" />}
        {label}
      </div>
      <div className="mt-0.5 text-base font-semibold text-fg tabular-nums">{value}</div>
      {sub && <div className="text-[11px] text-faint">{sub}</div>}
    </div>
  )
}

/* ------------------------------------------------------------------------------------- sortable table */

export interface SortCol<R> {
  key: string
  label: ReactNode
  /** sort value (default: row[key]); nulls sort last */
  value?: (r: R) => number | string | null | undefined
  /** cell content (default: the value as text) */
  render?: (r: R) => ReactNode
  align?: 'left' | 'right'
  sortable?: boolean
  /** hide below the sm breakpoint */
  wide?: boolean
  title?: string
  cellClass?: (r: R) => string | undefined
  cellStyle?: (r: R) => CSSProperties | undefined
}

/** A table whose headers sort (click again to flip). Scrolls inside its card when wider than the screen. */
export function SortTable<R>({
  rows,
  cols,
  rowKey,
  initialSort,
  initialDir = 'desc',
  minWidth,
  className,
  rowClass,
}: {
  rows: R[]
  cols: SortCol<R>[]
  rowKey: (r: R, i: number) => string
  initialSort?: string
  initialDir?: 'asc' | 'desc'
  minWidth?: number
  className?: string
  rowClass?: (r: R) => string | undefined
}) {
  const [sort, setSort] = useState<{ key: string | null; dir: 'asc' | 'desc' }>({ key: initialSort ?? null, dir: initialDir })
  const sorted = useMemo(() => {
    const c = cols.find((x) => x.key === sort.key)
    if (!c) return rows
    const get = c.value ?? ((r: R) => (r as Record<string, unknown>)[c.key] as number | string | null)
    const s = sort.dir === 'asc' ? 1 : -1
    return [...rows].sort((a, b) => {
      const x = get(a)
      const y = get(b)
      if (x === null || x === undefined) return 1
      if (y === null || y === undefined) return -1
      return (x < y ? -1 : x > y ? 1 : 0) * s
    })
  }, [rows, cols, sort])
  return (
    <div className={cx('overflow-x-auto', className)}>
      <table className="w-full text-[13px]" style={minWidth ? { minWidth } : undefined}>
        <thead>
          <tr className="border-b border-line text-xs text-faint">
            {cols.map((c) => {
              const active = sort.key === c.key
              const right = (c.align ?? 'right') === 'right'
              return (
                <th
                  key={c.key}
                  title={c.title}
                  aria-sort={active ? (sort.dir === 'asc' ? 'ascending' : 'descending') : undefined}
                  className={cx('py-1.5 font-medium', right ? 'text-right' : 'text-left', c.wide && 'hidden sm:table-cell')}
                >
                  {c.sortable === false ? (
                    c.label
                  ) : (
                    <button
                      type="button"
                      onClick={() => setSort({ key: c.key, dir: active && sort.dir === 'desc' ? 'asc' : 'desc' })}
                      className={cx('inline-flex min-h-7 items-center gap-0.5 rounded px-1 hover:text-fg', active && 'text-fg')}
                    >
                      {c.label}
                      <span className="w-2 text-[9px]" aria-hidden="true">
                        {active ? (sort.dir === 'asc' ? '▲' : '▼') : ''}
                      </span>
                    </button>
                  )}
                </th>
              )
            })}
          </tr>
        </thead>
        <tbody>
          {sorted.map((r, i) => (
            <tr key={rowKey(r, i)} className={cx('border-b border-line/60 last:border-0', rowClass?.(r))}>
              {cols.map((c) => (
                <td
                  key={c.key}
                  className={cx(
                    'px-1 py-1.5 tabular-nums',
                    (c.align ?? 'right') === 'right' ? 'text-right' : 'text-left',
                    c.wide && 'hidden sm:table-cell',
                    c.cellClass?.(r) ?? 'text-fg',
                  )}
                  style={c.cellStyle?.(r)}
                >
                  {c.render ? c.render(r) : String((c.value ?? ((x: R) => (x as Record<string, unknown>)[c.key]))(r) ?? '—')}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

/* ------------------------------------------------------------------------------------- multi-source panels */

/** A source's span and its gaps (market_volatility.coverage_note / market_options._month_coverage). */
export interface SourceCoverage {
  /** the source key (sourceColor / sourceSeams), when the backend sends it */
  key?: string
  label: string
  start: string
  end: string
  sessions?: number
  months?: number
  gaps: { start: string; end: string; sessions?: number; months?: number }[]
  more_gaps: number
}

/** One fixed colour per data source across the Market tabs (never reused for another source). */
export function sourceColor(p: Palette, key: string): string {
  const c: Record<string, string> = {
    optionsdx: p.neg,
    dolthub_spy: p.series[1],
    alpaca_spx: p.series[2],
    alpaca_spy: p.series[3],
    trades: p.accent,
  }
  return c[key] ?? p.series[4]
}

/** The one-line coverage note under a multi-source panel: every source's range and its gaps, from the data. */
export function CoverageNote({ items }: { items: SourceCoverage[] }) {
  if (!items.length) return null
  const size = (x: SourceCoverage['gaps'][number]) => x.sessions ?? x.months ?? 0
  const longest = (gs: SourceCoverage['gaps']) => [...gs].sort((a, b) => size(b) - size(a)).slice(0, 3).sort((a, b) => (a.start < b.start ? -1 : 1))
  const g = (x: SourceCoverage['gaps'][number]) => `${x.start}..${x.end} (${x.sessions ?? x.months}${x.sessions !== undefined ? ' sessions' : ' mo'})`
  return (
    <p className="px-4 pb-3 text-xs leading-relaxed text-muted">
      <span className="font-semibold text-fg">Coverage: </span>
      {items.map((c, i) => (
        <span key={c.label}>
          {i > 0 && '; '}
          {c.label} {c.start}..{c.end}
          {c.gaps.length ? `, ${c.gaps.length + c.more_gaps > 3 ? 'longest gaps' : 'gaps'} ${longest(c.gaps).map(g).join(', ')}${c.gaps.length + c.more_gaps > 3 ? ` (+${c.gaps.length + c.more_gaps - 3} shorter)` : ''}` : c.months !== undefined ? ', no missing months' : ', no gaps > 5 sessions'}
        </span>
      ))}
      .
    </p>
  )
}

/* ------------------------------------------------------------------------------------- Cboe put/call (shared) */

/** One Cboe product's numbers (optlab/market_cboe.py): ratios are puts per call; pct = share of the product's
    sessions since it starts at or below today (pct_5y: the last 1,260 sessions); oi_* from 2019-10-07 only. */
export interface CboeStats {
  date: string
  last: number | null
  prev: number | null
  last_10d: number | null
  oi_last: number | null
  pct: number | null
  pct_10d: number | null
  pct_5y: number | null
  pct_10d_5y: number | null
  oi_pct: number | null
  oi_n: number
  oi_since: string | null
  med: number | null
  p10: number | null
  p90: number | null
  med_5y: number | null
  n: number
  since: string
}
export interface CboeProduct {
  key: string
  label: string
  note: string | null
  stats: CboeStats
  history?: { date: string[]; ratio: (number | null)[]; ratio_10d: (number | null)[]; oi_ratio?: (number | null)[] }
}
/** Payload of market_cboe.subset(): the products a tab asked for, with per-product coverage from the data. */
export interface CboePc {
  products: CboeProduct[]
  coverage: SourceCoverage[]
  source: string
  etp_split: string
  oi_start: string
}

/** 0.583 -> "58th" */
export function ordPct(x: number | null | undefined): string {
  if (x === null || x === undefined || !Number.isFinite(x)) return '—'
  const n = Math.round(x * 100)
  return `${n}${['th', 'st', 'nd', 'rd'][n % 100 > 10 && n % 100 < 14 ? 0 : n % 10 < 4 ? n % 10 : 0]}`
}

const f2 = (x: number | null | undefined) => (x === null || x === undefined || !Number.isFinite(x) ? '—' : x.toFixed(2))
const yr = (d: string | null | undefined) => (d ? d.slice(0, 4) : '—')

/** A Cboe put/call panel: product selector, a stat per product (10-day average and its percentile since the
    product starts), and the selected product's daily ratio and 10-day average with its median. mode 'oi' draws
    every product's open-interest ratio instead (2019-10 on). */
export function CboePcPanel({
  data,
  title,
  sub,
  about,
  mode = 'volume',
  initialRange = '1Y',
  className,
  colors,
  pid,
  seams,
}: {
  data: CboePc | undefined
  title: ReactNode
  sub?: (p: CboeProduct) => ReactNode
  about?: ReactNode
  mode?: 'volume' | 'oi'
  initialRange?: RangeKey
  className?: string
  colors: (key: string) => string
  pid?: string
  /** in-chart source seams (sourceSeams()) drawn on the volume chart, e.g. Cboe's 2012-06-11 ETP split */
  seams?: (start: string | null) => { markArea?: unknown; markLine?: unknown } | null
}) {
  const phone = useIsPhone()
  const prods = data?.products.filter((x) => x.history) ?? []
  const [key, setKey] = useState<string>(prods[0]?.key ?? '')
  const [range, setRange] = useState<RangeKey>(initialRange)
  const cur = prods.find((x) => x.key === key) ?? prods[0]
  const p0 = usePaletteKit()
  const option = useMemo(() => {
    if (!cur?.history) return null
    const p = p0
    const end = cur.stats.date
    const start = rangeStart(end, range)
    const b = chartBase(p, phone, (v) => v.toFixed(2))
    if (mode === 'oi') {
      const series = prods
        .filter((x) => x.history?.oi_ratio)
        .map((x) => {
          const h = x.history!
          const i0 = Math.max(firstIndex(h.date, start), firstIndex(h.date, data?.oi_start ?? null))
          return line(x.label.replace(/ \(Cboe.*\)$/, ''), pairs(h.date, h.oi_ratio!, i0), colors(x.key), { lineStyle: { width: 1.6, color: colors(x.key) } })
        })
      return { ...b, grid: { ...b.grid, top: phone ? 56 : 36 }, ...timeAxes(p, phone, (v) => v.toFixed(1)), series }
    }
    const h = cur.history
    const i0 = firstIndex(h.date, start)
    const c = colors(cur.key)
    return {
      ...b,
      ...timeAxes(p, phone, (v) => v.toFixed(1)),
      series: [
        line('Daily', pairs(h.date, h.ratio, i0), p.faint, { lineStyle: { width: 1, color: p.faint, opacity: 0.6 }, ...(seams?.(start) ?? cboeSeam(cur.key, start, p)) }),
        line('10-day average', pairs(h.date, h.ratio_10d, i0), c, {
          lineStyle: { width: 2.2, color: c },
          markLine:
            cur.stats.med !== null
              ? { silent: true, symbol: 'none', lineStyle: { color: p.faint, type: [3, 3], width: 1 }, label: { color: p.faint, fontSize: 10, position: 'insideEndTop', formatter: `median since ${yr(cur.stats.since)} ${f2(cur.stats.med)}` }, data: [{ yAxis: cur.stats.med }] }
              : undefined,
        }),
      ],
    }
  }, [cur, prods, range, phone, mode, colors, data, p0, seams])
  if (!cur || !option) return null
  return (
    <Panel
      className={className}
      title={title}
      sub={sub ? sub(cur) : undefined}
      about={about}
      pid={pid}
      right={
        <div className="flex flex-wrap items-center gap-2">
          {mode === 'volume' && prods.length > 1 && (
            <div className={prods.length > 2 ? 'w-72' : 'w-44'}>
              <SegmentedKit label="Product" value={cur.key} onChange={setKey} options={prods.map((x) => ({ value: x.key, label: x.key === 'EQUITY' ? 'Equity' : x.key === 'TOTAL' ? 'Total' : x.key === 'INDEX' ? 'Index' : x.key }))} />
            </div>
          )}
          <RangeSel value={range} onChange={setRange} options={mode === 'oi' ? ['1Y', 'Max'] : ['1Y', '5Y', 'Max']} />
        </div>
      }
    >
      <div className={cx('grid gap-2 px-4', prods.length >= 4 ? 'grid-cols-2 md:grid-cols-4' : prods.length === 1 ? 'grid-cols-1 sm:grid-cols-3' : 'grid-cols-2')}>
        {prods.map((x) => {
          const s = x.stats
          return mode === 'oi' ? (
            <MiniStat key={x.key} label={x.label.replace(/ \(Cboe.*\)$/, '')} dot={colors(x.key)} value={f2(s.oi_last)} sub={`${ordPct(s.oi_pct)} pct since ${yr(s.oi_since)} · ${shortD(s.date)}`} />
          ) : (
            <MiniStat
              key={x.key}
              label={x.label}
              dot={x.key === cur.key ? colors(x.key) : undefined}
              value={f2(s.last_10d)}
              sub={`10d · ${ordPct(s.pct_10d)} pct since ${yr(s.since)} (${ordPct(s.pct_10d_5y)} 5y) · ${shortD(s.date)} ${f2(s.last)}`}
            />
          )
        })}
      </div>
      <div className="px-2 pb-1">
        <EChart option={option} height={phone ? 240 : 280} />
      </div>
      <CoverageNote items={data?.coverage ?? []} />
    </Panel>
  )
}

/** Cboe's EQUITY and INDEX ratios include ETF/ETN options until 2012-06-11, when Cboe split ETP out: one series,
    two definitions. Drawn as a labelled line when that date is in range (market_cboe.py docstring). */
export const CBOE_ETP_SPLIT = '2012-06-11'
function cboeSeam(key: string, start: string | null, p: Palette) {
  if ((key !== 'EQUITY' && key !== 'INDEX') || (start && start > CBOE_ETP_SPLIT)) return {}
  return {
    markLine: {
      silent: true,
      symbol: 'none',
      lineStyle: { color: p.faint, type: [2, 3], width: 1 },
      label: { color: p.faint, fontSize: 10, position: 'insideEndTop', formatter: 'ETP options split out' },
      data: [{ xAxis: CBOE_ETP_SPLIT }],
    },
    markArea: { silent: true, itemStyle: { color: p.faint, opacity: 0.06 }, data: [[{ xAxis: '2003-01-01' }, { xAxis: CBOE_ETP_SPLIT }]] },
  }
}

const shortD = (d: string | null | undefined) => (d ? new Date(`${d}T00:00:00Z`).toLocaleDateString('en-US', { month: 'short', day: 'numeric', timeZone: 'UTC' }) : '—')

/* ------------------------------------------------------------------------------------- panel badges (honesty) */

/** The tab payload's `panels` (optlab/market_panels.py), provided by TabBody to every Panel / SectionTitle below it. */
const PanelMetaCtx = createContext<Record<string, PanelInfo>>({})

export function usePanelInfo(pid: string | undefined): PanelInfo | null {
  const all = useContext(PanelMetaCtx)
  return pid ? (all[pid] ?? null) : null
}

const VERDICT: Record<PanelVerdict['status'], { label: string; cls: string }> = {
  validated: { label: 'Study: act', cls: 'border-pos/40 bg-pos/15 text-pos' },
  context: { label: 'Study: context, no edge', cls: 'border-line bg-panel-2 text-muted' },
  noise: { label: 'Study: noise', cls: 'border-neg/40 bg-neg-soft text-neg' },
  none: { label: 'No study · descriptive', cls: 'border-line bg-panel-2 text-faint' },
}
const FRESH: Record<PanelSource['status'], string> = {
  fresh: 'border-line bg-panel-2 text-faint',
  static: 'border-line bg-panel-2 text-faint',
  lagging: 'border-accent/40 bg-accent-soft text-accent',
  stale: 'border-warn/40 bg-warn/10 text-warn',
}
const chip = 'inline-flex min-h-6 items-center rounded-full border px-2 py-0.5 text-[10px] font-medium tracking-wide uppercase'

function sessionsTxt(s: PanelSource) {
  return s.behind === null ? '' : s.behind === 0 ? 'current' : `${s.behind} session${s.behind === 1 ? '' : 's'} old`
}

function freshText(s: PanelSource) {
  const d = `data to ${s.data_date ?? '—'}`
  if (s.status === 'stale') return `Stale · ${d}`
  if (s.status === 'static') return `Closed history · ${d}`
  if (s.status === 'lagging') return `Lags · ${d}`
  return d
}

function sourceLine(s: PanelSource) {
  const lim = s.check ? `${s.check.table} check: ${s.check.max_lag} ${s.check.basis} (newest ${s.check.newest?.slice(0, 16) ?? '—'})` : 'no freshness check'
  return `${s.label}: data to ${s.data_date ?? '—'} (${sessionsTxt(s) || '—'}); ${s.status}${s.status === 'stale' ? ' (the lake\'s freshness check fails)' : ''}; ${lim}${s.cadence ? `. ${s.cadence}` : ''}`
}

/** Two chips under a panel's title: the study verdict (with its study link) and the oldest source's data date,
    amber when the lake's freshness check on it fails, accent when it lags inside its limit (by design). */
export function PanelBadges({ info, className }: { info: PanelInfo; className?: string }) {
  const v = info.verdict
  const vs = v ? VERDICT[v.status] : null
  const worst = info.sources[0]
  return (
    <div className={cx('flex flex-wrap items-center gap-1.5', className)}>
      {!v || !vs ? null : v.study_url ? (
        <a href={v.study_url} target="_blank" rel="noreferrer" title={`${v.study}: ${v.note}`} className={cx(chip, vs.cls, 'hover:underline')}>
          {vs.label}
        </a>
      ) : (
        <span title={v.note} className={cx(chip, vs.cls)}>
          {vs.label}
        </span>
      )}
      {worst && (
        <span title={info.sources.map(sourceLine).join('\n')} className={cx(chip, FRESH[worst.status])} role={worst.status === 'stale' ? 'status' : undefined}>
          {freshText(worst)}
          {worst.status !== 'fresh' && worst.status !== 'static' && worst.behind ? ` · ${sessionsTxt(worst)}` : ''}
        </span>
      )}
    </div>
  )
}

/** The "About this data" lines behind the badges: every source's date and check, and the study's finding. */
export function PanelProvenance({ info }: { info: PanelInfo }) {
  const v = info.verdict
  return (
    <>
      {v && <p>
        <span className="font-semibold text-fg">Study: </span>
        {v.study_url ? (
          <a href={v.study_url} target="_blank" rel="noreferrer" className="text-accent hover:underline">
            {v.study}
          </a>
        ) : null}
        {v.study_url ? ' · ' : ''}
        {v.note}.
      </p>}
      {info.sources.length > 0 && (
        <ul className="list-disc space-y-0.5 pl-4">
          {info.sources.map((s) => (
            <li key={s.source} className={s.status === 'stale' ? 'text-warn' : undefined}>
              {sourceLine(s)}
            </li>
          ))}
        </ul>
      )}
    </>
  )
}

/* ------------------------------------------------------------------------------------- source seams (in-chart) */

/** One source's span on a stitched chart. */
export interface SeamSpan {
  key: string
  label: string
  start: string
  end: string
}

/** Shade each source's span in its own colour (sourceColor) and draw a labelled line where one source hands over to
    the next, clipped to the visible range. Spread the result into one series' options:
    line(name, data, c, { ...sourceSeams(spans, start, p) }). Spans sorted by start. */
export function sourceSeams(spans: SeamSpan[], start: string | null, p: Palette, colorOf: (key: string) => string = (k) => sourceColor(p, k)) {
  const vis = spans.filter((s) => !start || s.end >= start).sort((a, b) => (a.start < b.start ? -1 : 1))
  if (vis.length < 2) return {}   // one source in range: nothing is stitched, so no shading
  const hand = vis.slice(1).filter((s) => !start || s.start >= start)
  return {
    markArea: {
      silent: true,
      data: vis.map((s) => [
        { xAxis: start && s.start < start ? start : s.start, itemStyle: { color: colorOf(s.key), opacity: 0.07 }, label: { show: true, position: 'insideTopLeft', color: p.faint, fontSize: 10, formatter: s.label } },
        { xAxis: nextDay(s.end) },
      ]),
    },
    markLine: hand.length
      ? {
          silent: true,
          symbol: 'none',
          lineStyle: { color: p.faint, type: [2, 3], width: 1 },
          label: { color: p.faint, fontSize: 10, position: 'insideEndTop', formatter: (x: { name: string }) => x.name },
          data: hand.map((s) => ({ xAxis: s.start, name: `→ ${s.label}` })),
        }
      : undefined,
  }
}
