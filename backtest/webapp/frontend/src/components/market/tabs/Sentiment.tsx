/* Market tab "Sentiment" (#/market/sentiment, GET /api/market/sentiment, optlab/market_sentiment.py): insider buying
   (SEC Forms 3/4/5), analyst rating changes and the news pulse. Panels for this tab go in this file (and their data in
   optlab/market_sentiment.py); see kit.tsx for the building blocks. */
import { useMemo, useState } from 'react'
import { kmoney, shortDate, signClass, spct } from '../../../lib/format'
import { useIsPhone, usePalette } from '../../EChart'
import { cx, Segmented } from '../../ui'
import {
  AboutNote, type CboePc, CboePcPanel, chartBase, ChartCard, ordPct, firstIndex, heatBg, line, MiniStat, pairs, Panel, rangeStart, SectionTitle, type SortCol,
  SortTable, type TabMeta, TabBody, timeAxes, tipFmt, useMarketTab, useRange,
} from '../kit'

interface Cluster {
  issuer_cik: string
  symbol: string | null
  name: string | null
  sector: string | null
  insiders: number
  max_in_14d: number
  buy_days: number
  usd: number
  first_buy: string
  last_buy: string
  move: number | null
  px_date: string | null
  new_listing: boolean | null
  /** roles of the insiders buying in the lookback window (lake.insider_activity_roles) */
  officers?: number | null
  directors?: number | null
  ten_pct?: number | null
  other_role?: number | null
  ceo_cfo?: boolean | null
  plan_buyers?: number | null
  titles?: string[]
}
interface SectorRow {
  sector: string
  up: number
  down: number
  net: number
  init: number
  n: number
  names: number
  pt_med: number | null
  pt_n: number
}
interface NameRow {
  side: 'up' | 'down'
  symbol: string
  sector: string | null
  up: number
  down: number
  n: number
  last: string
  latest: string | null
  pt_med: number | null
}
interface TickerRow {
  symbol: string
  wk: number
  expected: number | null
  z: number | null
  ratio: number | null
  rk_n: number
  rk_z: number
  move: number | null
  headlines: string[]
}

export interface SentimentData extends TabMeta {
  insider: {
    data_end: string
    weeks: {
      date: string[]
      buyers: number[]
      sellers: number[]
      buy_usd: (number | null)[]
      sell_usd: (number | null)[]
      buyers4: number[]
      sellers4: number[]
      buy_usd4: (number | null)[]
      sell_usd4: (number | null)[]
      ratio4: (number | null)[]
      ratio4_pct: (number | null)[]
      /** distinct buying pairs by the owner's role (lake.insider_activity_roles), weekly and 4-week sums */
      buyers_officer?: (number | null)[]
      buyers_director?: (number | null)[]
      buyers_ten_percent_owner?: (number | null)[]
      buyers_officer4?: (number | null)[]
      buyers_director4?: (number | null)[]
      buyers_ten_percent_owner4?: (number | null)[]
      /** selling pairs whose filing ticked / did not tick the 10b5-1 box; NULL before plan_start */
      sellers_plan?: (number | null)[]
      sellers_noplan?: (number | null)[]
      sellers_noplan4?: (number | null)[]
    }
    plan_start?: string
    clusters: Cluster[]
    params: { min_insiders: number; window_days: number; lookback_days: number; min_usd: number; start: string }
  }
  analysts: {
    asof: string
    n30: number
    names30: number
    firms30: number
    up30: number
    down30: number
    pt_med30: number | null
    days: number
    sectors: SectorRow[]
    weekly: { date: string[]; up: number[]; down: number[]; n: number[] }
    names: NameRow[]
  }
  news: {
    daily: { date: string[]; n: number[]; avg7: number[] }
    level_break: string | null
    avg_base: number | null
    tickers: TickerRow[]
    week_from: string | null
    week_to: string | null
    names: number
    max_symbols: number
    min_mentions: number
  }
  /** Cboe equity and total put/call (optlab/market_cboe.py) */
  cboe_pc?: CboePc
}

export default function Sentiment() {
  const q = useMarketTab<SentimentData>('sentiment')
  return (
    <TabBody q={q} skeleton={3}>
      {(m) => (
        <>
          <PutCallSection m={m} />
          <InsiderSection m={m} />
          <AnalystSection m={m} />
          <NewsSection m={m} />
          <AboutNote>
            <p>
              Insider trades from lake.silver.insider_transactions (SEC Forms 3/4/5), rating changes from
              lake.silver.analyst_rating_changes (Yahoo), news from lake.silver.news and lake.news_symbols (Alpaca), read through the
              lake’s gold tables insider_activity, analyst_actions and news_mentions_daily, which the ETL updates as rows arrive. Lake
              snapshot {m.snapshot}, built in{' '}
              {m.seconds.toFixed(1)} s, cached 15 minutes.
            </p>
          </AboutNote>
        </>
      )}
    </TabBody>
  )
}

const ord = (x: number) => `${x}${['th', 'st', 'nd', 'rd'][x % 100 > 10 && x % 100 < 14 ? 0 : x % 10 < 4 ? x % 10 : 0]}`

/* ------------------------------------------------------------------------------------- options put/call (Cboe) */

function PutCallSection({ m }: { m: SentimentData }) {
  const p = usePalette()
  const c = m.cboe_pc
  if (!c?.products.length) return null
  const eq = c.products.find((x) => x.key === 'EQUITY')
  const mood = (x: number | null | undefined) =>
    x === null || x === undefined ? '' : x >= 0.8 ? 'more puts than usual (fear)' : x <= 0.2 ? 'more calls than usual (complacency, sometimes froth)' : 'a normal mix'
  return (
    <>
      <SectionTitle
        id="mk-putcall"
        title="Options put/call (Cboe)"
        sub={eq ? `Equity-option put/call 10-day average ${eq.stats.last_10d?.toFixed(2) ?? '—'} on ${shortDate(eq.stats.date)}: the ${ordPct(eq.stats.pct_10d)} percentile since ${eq.stats.since.slice(0, 4)}, ${mood(eq.stats.pct_10d)}. A contrarian gauge: extremes in either direction have tended to come near turns.` : undefined}
      />
      <CboePcPanel
        pid="sentiment_putcall"
        data={c}
        title="Put/call volume ratio, equity and total (Cboe, 2003–)"
        initialRange="5Y"
        colors={(k) => (k === 'EQUITY' ? p.accent : p.series[1])}
        sub={(x) => `${x.label}: ${x.stats.last?.toFixed(2) ?? '—'} puts per call on ${shortDate(x.stats.date)}, 10-day ${x.stats.last_10d?.toFixed(2) ?? '—'} (${ordPct(x.stats.pct_10d)} pct of ${x.stats.n.toLocaleString()} sessions since ${shortDate(x.stats.since)}; ${ordPct(x.stats.pct_10d_5y)} over 5 years; median ${x.stats.med?.toFixed(2) ?? '—'}).`}
        about={
          <>
            <p>
              Cboe's published U.S. options statistics (lake.cboe_put_call_daily, all exchanges): put volume ÷ call volume per session.{' '}
              <b>Equity</b> = single-stock options; <b>Total</b> = every listed option (equity, ETF/ETN and index). The put/call CSV archives
              cover 2003-10 to 2019-10, the daily statistics 2019-10-07 on; before {c.etp_split} Cboe counted ETF/ETN options in equity
              volume, so the early equity level is not quite the same series (the 5-year percentile avoids it).
            </p>
            <p>
              10-day average = the mean of the last 10 daily ratios. Percentile = share of the product's sessions since it starts at or below
              today. The equity ratio drifted lower in 2020–21 (retail call buying), which is why both full-history and 5-year percentiles are
              shown. Not part of any composite or signal on this page. Personal research use only (Cboe's terms): a chart, never a download.
            </p>
          </>
        }
      />
    </>
  )
}

/* ------------------------------------------------------------------------------------- insider buying */

/** The Sunday ending an ISO week that starts on `monday` (YYYY-MM-DD), as a short date. */
const weekEnd = (monday: string) => shortDate(new Date(Date.parse(`${monday}T00:00:00Z`) + 6 * 864e5).toISOString().slice(0, 10))

function InsiderSection({ m }: { m: SentimentData }) {
  const w = m.insider.weeks
  const i = w.date.length - 1
  const ratio = w.ratio4[i]
  const pctl = w.ratio4_pct[i]
  const end = i >= 0 ? weekEnd(w.date[i]) : '—'
  return (
    <>
      <SectionTitle
        id="mk-insider"
        title="Insider buying"
        pid="sentiment_insider_tiles"
        sub={`Open-market purchases vs sales by company insiders (SEC Form 4). Data ends ${shortDate(m.insider.data_end)}: the lake loads SEC's quarterly Form 345 files, so the newest quarter arrives after it closes.`}
      />
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <MiniStat label="Buyers, 4 weeks" value={i >= 0 ? w.buyers4[i].toLocaleString() : '—'} sub={`to ${end} · ${kmoney(w.buy_usd4[i])}`} />
        <MiniStat label="Sellers, 4 weeks" value={i >= 0 ? w.sellers4[i].toLocaleString() : '—'} sub={`to ${end} · ${kmoney(w.sell_usd4[i])}`} />
        <MiniStat label="Buyer / seller ratio" value={ratio?.toFixed(2) ?? '—'} sub={pctl !== null && pctl !== undefined ? `${ord(Math.round(pctl * 100))} pct since 2006` : undefined} />
        <MiniStat
          label="Cluster buys"
          value={String(m.insider.clusters.filter((c) => !c.new_listing).length)}
          sub={`companies (+${m.insider.clusters.filter((c) => c.new_listing).length} IPO), ${m.insider.params.lookback_days} days to ${shortDate(m.insider.data_end)}`}
        />
      </div>
      <div className="grid gap-4 lg:grid-cols-5">
        <InsiderHistory m={m} />
        <Clusters m={m} />
      </div>
    </>
  )
}

type RoleKey = 'all' | 'officer' | 'director' | 'ten_percent_owner'
const ROLE_LABEL: Record<RoleKey, string> = { all: 'All', officer: 'Officers', director: 'Directors', ten_percent_owner: '10% owners' }
const ROLE_SHORT: Record<RoleKey, string> = { all: 'All', officer: 'Off.', director: 'Dir.', ten_percent_owner: '10%' }

function InsiderHistory({ m }: { m: SentimentData }) {
  const p = usePalette()
  const phone = useIsPhone()
  const [range, setRange] = useRange('5Y')
  const [role, setRole] = useState<RoleKey>('all')
  const [noPlan, setNoPlan] = useState(false)
  const w = m.insider.weeks
  const i = w.date.length - 1
  const hasRoles = !!w.buyers_officer
  const buyers = role === 'all' || !hasRoles ? w.buyers : (w[`buyers_${role}` as const] ?? w.buyers)
  const sellers = noPlan && w.sellers_noplan ? w.sellers_noplan : w.sellers
  const option = useMemo(() => {
    const start = rangeStart(m.insider.data_end, range)
    const i0 = firstIndex(w.date, start)
    const ax = timeAxes(p, phone, (v) => String(v))
    const b = chartBase(p, phone, (v) => v.toLocaleString())
    const med = 0.5
    return {
      ...b,
      tooltip: { ...b.tooltip, valueFormatter: undefined, formatter: tipFmt([(v) => v.toLocaleString(), (v) => v.toLocaleString(), (v) => v.toFixed(2)]) },
      axisPointer: { link: [{ xAxisIndex: 'all' }] },
      grid: [
        { left: 8, right: phone ? 8 : 16, top: 32, height: '46%', containLabel: true },
        { left: 8, right: phone ? 8 : 16, top: '68%', bottom: 8, containLabel: true },
      ],
      xAxis: [
        { ...ax.xAxis, gridIndex: 0, axisLabel: { show: false } },
        { ...ax.xAxis, gridIndex: 1 },
      ],
      yAxis: [
        { ...ax.yAxis, gridIndex: 0, scale: false, min: 0 },
        { ...ax.yAxis, gridIndex: 1, splitNumber: 2, axisLabel: { color: p.faint, formatter: (v: number) => v.toFixed(1) }, name: '4-wk buyers / sellers', nameTextStyle: { color: p.faint, align: 'left' } },
      ],
      series: [
        line(role === 'all' ? 'Insiders buying' : `${ROLE_LABEL[role]} buying`, pairs(w.date, buyers, i0), p.pos),
        line(noPlan ? 'Insiders selling, no 10b5-1 plan' : 'Insiders selling', pairs(w.date, sellers, i0), p.neg),
        line('Buyer/seller ratio (4 wk)', pairs(w.date, w.ratio4, i0), p.accent, {
          xAxisIndex: 1,
          yAxisIndex: 1,
          markLine: { silent: true, symbol: 'none', data: [{ yAxis: med }], lineStyle: { color: p.faint, type: [4, 3] }, label: { show: false } },
        }),
      ],
    }
  }, [m, p, phone, range, w, buyers, sellers, role, noPlan])
  const ratio = w.ratio4[i]
  const pctl = w.ratio4_pct[i]
  const mood = pctl === null || pctl === undefined ? '' : pctl >= 0.8 ? 'unusually heavy buying' : pctl <= 0.2 ? 'unusually light buying' : 'a normal mix'
  return (
    <ChartCard
      className="lg:col-span-2"
      pid="sentiment_insider_weekly"
      title="Buyers vs sellers per week"
      sub={
        i >= 0
          ? `In the 4 weeks to ${weekEnd(w.date[i])}, ${w.buyers4[i].toLocaleString()} insiders bought and ${w.sellers4[i].toLocaleString()} sold: ratio ${ratio?.toFixed(2)}, the ${ord(Math.round((pctl ?? 0) * 100))} percentile since 2006 (${mood}).`
          : 'No insider data.'
      }
      option={option}
      range={[range, setRange]}
      ranges={['1Y', '5Y', 'Max']}
      height={[280, 320]}
      right={
        hasRoles ? (
          <div className="flex flex-wrap items-center gap-2">
            <div className="w-56">
              <Segmented<RoleKey> label="Buyers by role" size="sm" value={role} onChange={setRole} options={(Object.keys(ROLE_LABEL) as RoleKey[]).map((k) => ({ value: k, label: ROLE_SHORT[k] }))} />
            </div>
            {w.sellers_noplan && (
              <label className="flex min-h-9 items-center gap-1.5 text-xs text-muted sm:min-h-7" title={`Sales on filings that did not tick the Rule 10b5-1 box; the box exists from ${m.insider.plan_start ?? '2023-04-01'}`}>
                <input type="checkbox" checked={noPlan} onChange={(e) => setNoPlan(e.target.checked)} />
                Sellers without a 10b5-1 plan
              </label>
            )}
          </div>
        ) : undefined
      }
      about={
        <>
          <p>
            Roles and the 10b5-1 box come from lake.insider_activity_roles (each owner's Form 4 boxes; the most senior counts: officer,
            then director, then 10% owner; ~2% of lines have no box ticked and appear only under All). The 10b5-1 box was added to Forms 4/5
            on {m.insider.plan_start ?? '2023-04-01'}, so the no-plan sellers line starts there; about half of sales since then were
            pre-planned. The 4-week ratio below always uses all buyers and all sellers.
          </p>
          <p>
            Distinct (company, insider) pairs per ISO week with a non-derivative code P purchase (acquired) or code S sale (disposed);
            grants, option exercises, tax withholding and gifts are left out. The table has no security title, so non-derivative
            stands in for common stock. A 4/A restating a trade is counted once (identical lines are folded across accessions).
            Lines dated in the future, with no price, or over $500M (data-entry errors) are dropped.
          </p>
          <p>
            Weeks run to the last complete week before {shortDate(m.insider.data_end)}, the newest day with at least 60% of a normal
            day's filings. Trade dates are shown; the market learns of a trade up to two business days later. The dashed line marks
            0.5 (one buyer for every two sellers). Dense from 2006.
          </p>
        </>
      }
    />
  )
}

function roleText(r: Cluster) {
  const parts: string[] = []
  if (r.officers) parts.push(`${r.officers} off`)
  if (r.directors) parts.push(`${r.directors} dir`)
  if (r.ten_pct) parts.push(`${r.ten_pct} 10%`)
  if (r.other_role) parts.push(`${r.other_role} other`)
  return parts.join(' · ') || '—'
}

function Clusters({ m }: { m: SentimentData }) {
  const [hideIpo, setHideIpo] = useState(true)
  const [offOnly, setOffOnly] = useState(false)
  const prm = m.insider.params
  const hasRoles = m.insider.clusters.some((c) => c.officers !== undefined)
  const rows = m.insider.clusters.filter((c) => (!hideIpo || !c.new_listing) && (!offOnly || (c.officers ?? 0) > 0))
  const ipo = m.insider.clusters.filter((c) => c.new_listing).length
  const top = rows[0]
  const cols: SortCol<Cluster>[] = [
    {
      key: 'symbol',
      label: 'Company',
      align: 'left',
      value: (r) => r.symbol ?? r.name ?? r.issuer_cik,
      render: (r) => (
        <div className="max-w-[11rem] min-w-0 sm:max-w-[16rem]">
          <span className="font-semibold text-fg">{r.symbol ?? '—'}</span>
          {r.new_listing && <span className="ml-1.5 rounded border border-line px-1 text-[10px] text-faint">IPO</span>}
          <div className="truncate text-[11px] text-faint" title={r.name ?? undefined}>
            {r.name ?? `CIK ${r.issuer_cik}`}
          </div>
        </div>
      ),
    },
    { key: 'sector', label: 'Sector', align: 'left', wide: true, render: (r) => <span className="text-muted">{r.sector ?? '—'}</span> },
    { key: 'insiders', label: 'Insiders', title: 'Distinct insiders buying in the window' },
    ...(hasRoles
      ? [
          {
            key: 'officers',
            label: 'Roles',
            align: 'left' as const,
            title: 'Buyers by role (officer, director, 10% owner) in the window; CEO/CFO when one of them bought; plan = buyers whose filing ticked the 10b5-1 box',
            value: (r: Cluster) => (r.officers ?? 0) * 100 + (r.directors ?? 0),
            render: (r: Cluster) => (
              <span className="text-muted" title={r.titles?.join('; ') || undefined}>
                {roleText(r)}
                {r.ceo_cfo && <span className="ml-1 rounded border border-line px-1 text-[10px] text-fg">CEO/CFO</span>}
                {(r.plan_buyers ?? 0) > 0 && <span className="ml-1 rounded border border-line px-1 text-[10px] text-faint">{r.plan_buyers} plan</span>}
              </span>
            ),
          },
        ]
      : []),
    { key: 'usd', label: 'Bought', render: (r) => kmoney(r.usd) },
    { key: 'first_buy', label: 'First', wide: true, render: (r) => shortDate(r.first_buy) },
    { key: 'last_buy', label: 'Latest', render: (r) => shortDate(r.last_buy) },
    {
      key: 'move',
      label: 'Since 1st buy',
      title: 'Price change from the close on or before the first buy to the latest close',
      render: (r) => <span className={signClass(r.move)}>{spct(r.move, 1)}</span>,
    },
  ]
  return (
    <Panel
      className="lg:col-span-3"
      pid="sentiment_clusters"
      title="Cluster buys"
      sub={
        top
          ? `${rows.length} companies had ${prm.min_insiders}+ insiders buying within ${prm.window_days} days in the ${prm.lookback_days} days to ${shortDate(m.insider.data_end)}. Largest: ${top.symbol ?? top.name} ${kmoney(top.usd)} from ${top.insiders} insiders${top.move !== null ? `, ${spct(top.move, 1)} since` : ''}.`
          : 'No cluster buys in the window.'
      }
      right={
        <div className="flex flex-wrap items-center gap-3">
          <label className="flex min-h-9 items-center gap-1.5 text-xs text-muted sm:min-h-7">
            <input type="checkbox" checked={hideIpo} onChange={(e) => setHideIpo(e.target.checked)} />
            Hide IPO buys ({ipo})
          </label>
          {hasRoles && (
            <label className="flex min-h-9 items-center gap-1.5 text-xs text-muted sm:min-h-7">
              <input type="checkbox" checked={offOnly} onChange={(e) => setOffOnly(e.target.checked)} />
              Officer among buyers
            </label>
          )}
        </div>
      }
      about={
        <>
          <p>
            A cluster: at least {prm.min_insiders} distinct insiders buying the same company on the open market within any{' '}
            {prm.window_days}-day span inside the window. Only insider-days of {kmoney(prm.min_usd)}+ count. Bought = all such
            purchases in the window. IPO = the stock started trading in the window (insiders buying in the offering, not in the
            market). Tickers map from the issuer CIK (lake.issuer_links; ETFs and preferreds left out); a few CIKs have no ticker.
          </p>
          <p>
            Roles: each buyer's Form 4 boxes in the {prm.lookback_days}-day window (lake.insider_activity_roles; most senior flag: officer, then
            director, then 10% owner); hover for officer titles as filed. Plan = buyers whose filing ticked the Rule 10b5-1 box (since
            2023-04; a pre-planned buy says less than a discretionary one).
          </p>
          <p>Moves are to the latest close; the trades themselves end {shortDate(m.insider.data_end)}.</p>
        </>
      }
    >
      <div className="max-h-[420px] overflow-y-auto px-4 pb-3">
        <SortTable rows={rows} cols={cols} rowKey={(r) => r.issuer_cik} initialSort="usd" />
      </div>
    </Panel>
  )
}

/* ------------------------------------------------------------------------------------- analyst activity */

function AnalystSection({ m }: { m: SentimentData }) {
  const a = m.analysts
  const net = a.up30 - a.down30
  const s = [...a.sectors].filter((x) => x.sector !== 'Unknown').sort((x, y) => x.net - y.net)
  const weak = s[0]
  const strong = s[s.length - 1]
  return (
    <>
      <SectionTitle
        id="mk-analysts"
        title="Analyst activity"
        sub={`Last ${a.days} days to ${shortDate(a.asof)}: ${a.up30} upgrades vs ${a.down30} downgrades (net ${net >= 0 ? '+' : ''}${net}) across ${a.names30.toLocaleString()} names and ${a.firms30} firms${weak && strong ? `; weakest ${weak.sector} (${weak.net >= 0 ? '+' : ''}${weak.net}), strongest ${strong.sector} (${strong.net >= 0 ? '+' : ''}${strong.net})` : ''}.`}
      />
      <div className="grid gap-4 lg:grid-cols-5">
        <SectorTable m={m} />
        <AnalystWeekly m={m} />
      </div>
      <TopNames m={m} />
    </>
  )
}

function SectorTable({ m }: { m: SentimentData }) {
  const a = m.analysts
  const cols: SortCol<SectorRow>[] = [
    { key: 'sector', label: 'Sector', align: 'left', render: (r) => <span className="font-medium text-fg">{r.sector}</span> },
    { key: 'up', label: 'Up', cellClass: () => 'text-pos' },
    { key: 'down', label: 'Down', cellClass: () => 'text-neg' },
    {
      key: 'net',
      label: 'Net',
      render: (r) => `${r.net > 0 ? '+' : ''}${r.net}`,
      cellStyle: (r) => ({ background: heatBg(r.net, 30) }),
    },
    { key: 'init', label: 'Inits', wide: true, cellClass: () => 'text-muted' },
    {
      key: 'pt_med',
      label: 'PT chg',
      title: 'Median price-target change of the rating actions that carried a target',
      render: (r) => <span className={signClass(r.pt_med)}>{spct(r.pt_med, 1)}</span>,
    },
  ]
  return (
    <Panel
      className="lg:col-span-2"
      pid="sentiment_analysts"
      title="Upgrades − downgrades by sector"
      sub={`Last ${a.days} days. Median price-target change across all actions: ${spct(a.pt_med30, 1)}.`}
      about={
        <p>
          One row per (symbol, firm, time) rating action. Up / down = upgrades / downgrades; inits = coverage started; the rest are
          maintained or reiterated ratings. PT chg = median of new target / prior target − 1 over the actions with both. Sector from
          lake.silver.profiles (Yahoo).
        </p>
      }
    >
      <div className="px-4 pb-3">
        <SortTable rows={a.sectors} cols={cols} rowKey={(r) => r.sector} initialSort="net" />
      </div>
    </Panel>
  )
}

function AnalystWeekly({ m }: { m: SentimentData }) {
  const p = usePalette()
  const phone = useIsPhone()
  const [range, setRange] = useRange('1Y')
  const w = m.analysts.weekly
  const option = useMemo(() => {
    const i0 = firstIndex(w.date, rangeStart(m.analysts.asof, range))
    const net = w.date.map((_, i) => w.up[i] - w.down[i])
    const ax = timeAxes(p, phone, (v) => String(v))
    return {
      ...chartBase(p, phone, (v) => String(Math.round(v))),
      ...ax,
      series: [
        line('Upgrades', pairs(w.date, w.up, i0), p.pos, { lineStyle: { width: 1.2, color: p.pos } }),
        line('Downgrades', pairs(w.date, w.down.map((x) => -x), i0), p.neg, { lineStyle: { width: 1.2, color: p.neg } }),
        {
          name: 'Net',
          type: 'bar',
          data: pairs(w.date, net, i0),
          itemStyle: { color: p.accent, opacity: 0.55 },
          barMaxWidth: 6,
          markLine: { silent: true, symbol: 'none', data: [{ yAxis: 0 }], lineStyle: { color: p.faint }, label: { show: false } },
        },
      ],
    }
  }, [m, p, phone, range, w])
  const i = w.date.length - 1
  const last4 = w.date.slice(-4).map((_, k) => w.up[i - k] - w.down[i - k])
  const net4 = last4.reduce((x, y) => x + y, 0)
  return (
    <ChartCard
      className="lg:col-span-3"
      pid="sentiment_analysts"
      title="Upgrades and downgrades per week"
      sub={`Net ${net4 >= 0 ? '+' : ''}${net4} over the last 4 full weeks (to the week of ${shortDate(w.date[i])}). Downgrades plotted below zero.`}
      option={option}
      range={[range, setRange]}
      ranges={['1Y', '5Y', 'Max']}
      height={[240, 290]}
      about={
        <p>
          Weeks whose Monday–Friday all fall on or before the newest rating ({shortDate(m.analysts.asof)}). Collected per symbol from
          Yahoo, so the history is denser in later years (~11k actions in 2012, ~60k a year since 2024): compare recent weeks with
          recent weeks, not with 2012.
        </p>
      }
    />
  )
}

function TopNames({ m }: { m: SentimentData }) {
  const up = m.analysts.names.filter((r) => r.side === 'up')
  const down = m.analysts.names.filter((r) => r.side === 'down')
  const List = ({ rows, title, side }: { rows: NameRow[]; title: string; side: 'up' | 'down' }) => (
    <div className="min-w-0">
      <div className="mb-1 text-[11px] font-medium tracking-wide text-faint uppercase">{title}</div>
      <table className="w-full table-fixed text-[13px]">
        <thead>
          <tr className="border-b border-line text-xs text-faint">
            <th className="w-16 py-1 text-left font-medium">Ticker</th>
            <th className="w-12 py-1 text-right font-medium">{side === 'up' ? 'Up' : 'Down'}</th>
            <th className="w-12 py-1 text-right font-medium">{side === 'up' ? 'Down' : 'Up'}</th>
            <th className="py-1 pl-3 text-left font-medium">Latest change</th>
            <th className="hidden w-16 py-1 text-right font-medium sm:table-cell">PT chg</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.symbol} className="border-b border-line/60 last:border-0">
              <td className="py-1.5 font-semibold text-fg">{r.symbol}</td>
              <td className={cx('py-1.5 text-right tabular-nums', side === 'up' ? 'text-pos' : 'text-neg')}>{side === 'up' ? r.up : r.down}</td>
              <td className="py-1.5 text-right text-muted tabular-nums">{side === 'up' ? r.down : r.up}</td>
              <td className="truncate py-1.5 pl-3 text-xs text-muted" title={r.latest ?? undefined}>
                {r.latest ?? '—'}
              </td>
              <td className={cx('hidden py-1.5 text-right tabular-nums sm:table-cell', signClass(r.pt_med))}>{spct(r.pt_med, 1)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
  return (
    <Panel
      pid="sentiment_analysts"
      title="Most upgraded and downgraded names"
      sub={`Last ${m.analysts.days} days.${up[0] ? ` Most upgrades: ${up[0].symbol} (${up[0].up}).` : ''}${down[0] ? ` Most downgrades: ${down[0].symbol} (${down[0].down}).` : ''}`}
      about={<p>Counts of rating actions per symbol; latest change = the newest upgrade or downgrade (firm: from → to). PT chg = median price-target change across the symbol's actions.</p>}
    >
      <div className="grid gap-5 px-4 pb-4 md:grid-cols-2">
        <List rows={up} title="Most upgrades" side="up" />
        <List rows={down} title="Most downgrades" side="down" />
      </div>
    </Panel>
  )
}

/* ------------------------------------------------------------------------------------- news pulse */

function NewsSection({ m }: { m: SentimentData }) {
  const n = m.news
  return (
    <>
      <SectionTitle
        id="mk-news"
        title="News pulse"
        sub={`Alpaca news flow and the tickers getting unusual coverage in the week ${shortDate(n.week_from)}–${shortDate(n.week_to)}.`}
      />
      <div className="grid gap-4 lg:grid-cols-5">
        <NewsDaily m={m} />
        <NewsTickers m={m} />
      </div>
    </>
  )
}

function NewsDaily({ m }: { m: SentimentData }) {
  const p = usePalette()
  const phone = useIsPhone()
  const [range, setRange] = useRange('3M')
  const d = m.news.daily
  const n = m.news
  const option = useMemo(() => {
    const i0 = firstIndex(d.date, rangeStart(d.date[d.date.length - 1] ?? m.as_of, range))
    return {
      ...chartBase(p, phone, (v) => Math.round(v).toLocaleString()),
      ...timeAxes(p, phone, (v) => (v >= 1000 ? `${v / 1000}k` : String(v)), { scale: false, min: 0 }),
      series: [
        {
          name: 'Articles',
          type: 'bar',
          data: pairs(d.date, d.n, i0),
          itemStyle: { color: p.bench, opacity: 0.6 },
          barMaxWidth: 8,
          ...(n.level_break && n.level_break >= d.date[i0]
            ? { markLine: { silent: true, symbol: 'none', data: [{ xAxis: n.level_break }], lineStyle: { color: p.warn, type: [4, 3] }, label: { show: true, formatter: 'collection step', color: p.warn, fontSize: 10, position: 'insideEndTop' } } }
            : {}),
        },
        line('7-day average', pairs(d.date, d.avg7, i0), p.accent, { lineStyle: { width: 2, color: p.accent } }),
      ],
    }
  }, [m, p, phone, range, d, n])
  const last = d.avg7[d.avg7.length - 1]
  const ratio = n.avg_base ? last / n.avg_base : null
  return (
    <ChartCard
      className="lg:col-span-2"
      pid="sentiment_news_daily"
      title="Articles per day"
      sub={
        `${Math.round(last).toLocaleString()} a day over the last 7 days` +
        (n.avg_base ? ` vs ${Math.round(n.avg_base).toLocaleString()} ${n.level_break ? `since ${shortDate(n.level_break)}` : 'over the year'} (${ratio?.toFixed(2)}×).` : '.') +
        (n.level_break ? ` Counts step up on ${shortDate(n.level_break)}: a collection change, not a news surge.` : '')
      }
      option={option}
      range={[range, setRange]}
      ranges={['3M', '1Y']}
      height={[220, 260]}
      about={
        <p>
          All Alpaca articles per US/Eastern calendar day, with or without tickers (lake.silver.news); the newest day is left out
          until 20:00 ET. A level break is the first weekday whose count and following 10-weekday median are at least twice (or at
          most half) the prior 40-weekday median; before {shortDate(n.level_break)} the backfill holds ~1k articles a weekday, after
          it ~3k, so compare only within one level.
        </p>
      }
    />
  )
}

function NewsTickers({ m }: { m: SentimentData }) {
  const n = m.news
  const [mode, setMode] = useState<'z' | 'n'>('z')
  const rows = n.tickers.filter((r) => (mode === 'z' ? r.rk_z <= 15 : r.rk_n <= 25))
  const top = [...n.tickers].sort((a, b) => a.rk_z - b.rk_z)[0]
  const cols: SortCol<TickerRow>[] = [
    { key: 'symbol', label: 'Ticker', align: 'left', render: (r) => <span className="font-semibold text-fg">{r.symbol}</span> },
    { key: 'wk', label: 'Mentions', title: 'Articles this week (tagging at most 10 symbols)' },
    { key: 'expected', label: 'Usual', title: "Mentions expected at the ticker's usual share of coverage (12 prior weeks)", render: (r) => r.expected?.toFixed(1) ?? '—', cellClass: () => 'text-muted' },
    { key: 'ratio', label: '× usual', render: (r) => (r.ratio === null ? 'new' : `${r.ratio.toFixed(1)}×`), wide: true },
    { key: 'z', label: 'z', title: 'Standard deviations above its usual share of coverage', render: (r) => r.z?.toFixed(1) ?? '—', cellStyle: (r) => ({ background: heatBg(r.z, 8) }) },
    { key: 'move', label: 'Week', title: 'Price change over the same 5 sessions', render: (r) => <span className={signClass(r.move)}>{spct(r.move, 1)}</span> },
  ]
  const heads = [...n.tickers].filter((r) => r.headlines.length).sort((a, b) => a.rk_z - b.rk_z).slice(0, 6)
  return (
    <Panel
      className="lg:col-span-3"
      pid="sentiment_news_tickers"
      title="Most-covered tickers this week"
      sub={
        top
          ? `${top.symbol} drew ${top.wk} articles, ${top.ratio?.toFixed(1)}× its usual share (z ${top.z?.toFixed(1)}), and moved ${spct(top.move, 1)} on the week. ${n.names.toLocaleString()} tickers were mentioned.`
          : 'No ticker mentions this week.'
      }
      right={
        <div role="radiogroup" aria-label="Ranking" className="flex rounded-lg border border-line bg-panel-2 p-0.5">
          {(
            [
              ['z', 'Unusual'],
              ['n', 'Most mentioned'],
            ] as const
          ).map(([v, label]) => (
            <button
              key={v}
              type="button"
              role="radio"
              aria-checked={mode === v}
              onClick={() => setMode(v)}
              className={cx('min-h-9 rounded-md px-2 text-xs sm:min-h-7', mode === v ? 'bg-raised font-medium text-fg ring-1 ring-line-strong' : 'text-muted hover:text-fg')}
            >
              {label}
            </button>
          ))}
        </div>
      }
      about={
        <>
          <p>
            Mentions = articles per ticker (lake.news_symbols, renames mapped to the current ticker) over the 5 sessions{' '}
            {shortDate(n.week_from)}–{shortDate(n.week_to)} (an article belongs to the first session whose close is at or after it).
            Articles tagging more than {n.max_symbols} tickers are left out. Usual / z compare the ticker's share of all mentions with
            its share in the 12 five-session blocks before, so a change in how many articles are collected cancels out; z uses the
            standard deviation of those 12 shares (at least one mention of an average block). Unusual ranks names with{' '}
            {n.min_mentions}+ mentions by z.
          </p>
          <p>Headlines are titles only (no article bodies), the two newest per ticker.</p>
        </>
      }
    >
      <div className="px-4 pb-2">
        <SortTable rows={rows} cols={cols} rowKey={(r) => r.symbol} initialSort={mode === 'z' ? 'z' : 'wk'} key={mode} />
      </div>
      {heads.length > 0 && (
        <div className="px-4 pb-3">
          <div className="mb-1 text-[11px] font-medium tracking-wide text-faint uppercase">Latest headlines, most unusual names</div>
          <ul className="space-y-1.5">
            {heads.map((r) => (
              <li key={r.symbol} className="text-xs">
                <span className="mr-1.5 font-semibold text-fg">{r.symbol}</span>
                <span className="text-muted">{r.headlines.join(' · ')}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </Panel>
  )
}

