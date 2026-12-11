import { useEffect, useState } from 'react'
import { useStore } from '../store'
import { num, shortDate } from '../lib/format'
import { holdingsString, overlayWhat } from '../lib/portfolio'
import type { AppMode } from '../types'
import { useElapsed } from './RunButton'
import { cx, Icon, Segmented, Spinner } from './ui'
import { useAssistant } from '../assistant/store'
import { useMarketTabs } from './market/tabStore'
import { ConfigJsonButton } from './ConfigJson'

function ModeSwitch() {
  const mode = useStore((s) => s.mode)
  const setMode = useStore((s) => s.setMode)
  const has = useStore((s) => !s.meta || !!s.meta.portfolio)
  return (
    <Segmented<AppMode>
      label="Mode"
      size="sm"
      value={mode}
      onChange={(m) => (m === 'portfolio' && !has ? undefined : setMode(m))}
      options={[
        { value: 'options', label: 'Options' },
        { value: 'portfolio', label: has ? 'Portfolio' : 'Portfolio (n/a)' },
        { value: 'market', label: 'Market' },
      ]}
    />
  )
}

/** Suggestions for the ticker inputs: index underlyings (SPX) with their data-range note. */
export function IndexTickerList() {
  const idx = useStore((s) => s.meta?.index_tickers)
  return (
    <datalist id="optlab-index-tickers">
      {Object.entries(idx ?? {}).map(([k, v]) => (
        <option key={k} value={k}>
          {`${v.name}: options from ${v.options_start}`}
        </option>
      ))}
      {['SPY', 'QQQ', 'IWM'].map((k) => (
        <option key={k} value={k} />
      ))}
    </datalist>
  )
}

function TickerBox() {
  const config = useStore((s) => s.config)
  const ticker = useStore((s) => s.ticker)
  const loading = useStore((s) => s.tickerLoading)
  const since = useStore((s) => s.tickerSince)
  const error = useStore((s) => s.tickerError)
  const loadTicker = useStore((s) => s.loadTicker)
  const [text, setText] = useState(config?.ticker ?? '')
  const secs = useElapsed(since, !!loading)

  useEffect(() => {
    if (config?.ticker) setText(config.ticker)
  }, [config?.ticker])

  const submit = () => {
    const t = text.trim().toUpperCase()
    if (t && t !== ticker?.ticker) void loadTicker(t)
    else setText(ticker?.ticker ?? t)
  }

  return (
    <form
      className="flex min-w-0 items-center gap-2"
      onSubmit={(e) => {
        e.preventDefault()
        submit()
      }}
    >
      <label
        className={cx(
          'flex h-9 w-[5.5rem] shrink-0 items-center gap-1.5 rounded-md border bg-panel-2 px-2 transition-colors focus-within:border-accent focus-within:ring-2 focus-within:ring-accent-soft',
          error ? 'border-neg' : 'border-line',
        )}
      >
        <Icon name="search" className="size-3.5 shrink-0 text-faint" />
        <input
          aria-label="Ticker"
          list="optlab-index-tickers"
          value={text}
          onChange={(e) => setText(e.target.value.toUpperCase())}
          onBlur={submit}
          spellCheck={false}
          autoCapitalize="characters"
          className="w-full min-w-0 bg-transparent text-sm font-semibold tracking-wide text-fg uppercase outline-none focus-visible:outline-none"
        />
      </label>
      <div className="min-w-0 text-xs leading-tight">
        {loading ? (
          <div className="flex items-center gap-1.5 text-muted">
            <Spinner className="size-3.5 text-accent" />
            <span className="truncate">
              Loading {loading}… {secs.toFixed(0)}s
              <span className="hidden text-faint md:inline"> · first load takes ~15 s</span>
            </span>
          </div>
        ) : error ? (
          <div className="truncate text-neg" title={error}>
            {error}
          </div>
        ) : ticker ? (
          <>
            <div className="font-semibold text-fg tabular-nums">{num(ticker.spot)}</div>
            <div className="truncate text-faint" title={ticker.note ?? undefined}>
              {shortDate(ticker.last_date)}
              {ticker.kind === 'index' ? (
                <span className="text-warn"> · options from {shortDate(ticker.options_start)}</span>
              ) : (
                <span className="hidden md:inline"> · snapshot {ticker.snapshot}</span>
              )}
            </div>
          </>
        ) : null}
      </div>
    </form>
  )
}

function MarketBox() {
  const e = useMarketTabs((s) => s.tabs[s.active])
  const m = e?.data as { as_of: string | null; snapshot: number } | null | undefined
  const loading = e?.loading ?? true
  if (!m) {
    return loading ? (
      <div className="flex items-center gap-1.5 text-xs text-muted">
        <Spinner className="size-3.5 text-accent" /> Loading market…
      </div>
    ) : null
  }
  return (
    <div className="min-w-0 text-xs leading-tight">
      <div className="truncate font-semibold text-fg">US market</div>
      <div className="truncate text-faint">
        as of {shortDate(m.as_of)}
        <span className="hidden md:inline"> · snapshot {m.snapshot}</span>
      </div>
    </div>
  )
}

function PortfolioBox() {
  const pf = useStore((s) => s.pf)
  const on = useStore((s) => s.overlayOn)
  const overlay = useStore((s) => s.overlay)
  if (!pf) return null
  return (
    <div className="min-w-0 text-xs leading-tight">
      <div className="truncate font-semibold text-fg">{holdingsString(pf, 4)}</div>
      <div className="truncate text-faint">
        {num(pf.leverage)}× · vs {pf.benchmark}
        {on && overlay ? ` · ${overlayWhat(overlay)}${['Covered call', 'Collar'].includes(overlay.structure) ? '' : ' overlay'}` : ''}
      </div>
    </div>
  )
}

export function TopBar() {
  const mode = useStore((s) => s.mode)
  const ticker = useStore((s) => s.ticker)
  const loading = useStore((s) => s.tickerLoading)
  const refresh = useStore((s) => s.refreshTicker)
  const theme = useStore((s) => s.theme)
  const setTheme = useStore((s) => s.setTheme)
  const setDrawer = useStore((s) => s.setDrawer)
  const nRuns = useStore((s) => s.runs.length)
  const portfolio = mode === 'portfolio'
  const isMarket = mode === 'market'
  const marketLoading = useMarketTabs((s) => s.tabs[s.active]?.loading ?? false)
  const refreshMarket = useMarketTabs((s) => s.refresh)
  const openDescribe = useAssistant((s) => s.openDescribe)

  return (
    <header className="sticky top-0 z-30 border-b border-line bg-panel/95 backdrop-blur supports-[backdrop-filter]:bg-panel/80">
      <IndexTickerList />
      <div className="flex h-14 items-center gap-2 px-3 sm:gap-3 sm:px-4">
        <div className="flex shrink-0 items-center gap-2">
          <svg viewBox="0 0 32 32" className="size-7" aria-hidden="true">
            <rect width="32" height="32" rx="8" fill="var(--raised)" />
            <path
              d="M5 22 L13 22 L19 10 L27 10"
              fill="none"
              stroke="var(--accent)"
              strokeWidth="3"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          </svg>
          <span className="hidden text-[15px] font-semibold tracking-tight text-fg min-[420px]:inline">Optlab</span>
        </div>

        <div className="hidden w-[12.5rem] shrink-0 sm:block md:w-[13.5rem] lg:w-[16rem]">
          <ModeSwitch />
        </div>

        <div className="mx-1 hidden h-6 w-px bg-line sm:block" />

        {isMarket ? <MarketBox /> : portfolio ? <PortfolioBox /> : <TickerBox />}

        <div className="ml-auto flex shrink-0 items-center gap-0.5 sm:gap-1">
          <button
            type="button"
            onClick={openDescribe}
            aria-label="Describe a backtest"
            title="Describe a backtest in plain English"
            className="mr-1 hidden h-9 items-center gap-1.5 rounded-md border border-accent/40 bg-accent-soft px-2.5 text-sm font-medium text-fg hover:border-accent sm:flex"
          >
            <Icon name="spark" className="size-3.5 text-accent" />
            <span className="hidden md:inline">Describe a backtest</span>
            <span className="md:hidden">Describe</span>
          </button>
          {isMarket && (
            <button
              type="button"
              onClick={() => void refreshMarket()}
              disabled={marketLoading}
              title="Rebuild this Market tab from the lake's newest snapshot (other tabs refresh when next opened)"
              aria-label="Refresh market data from the lake"
              className="flex size-10 items-center justify-center rounded-md text-muted hover:bg-raised hover:text-fg disabled:opacity-40 sm:size-9"
            >
              <Icon name="refresh" className={cx('size-4', marketLoading && 'animate-spin')} />
            </button>
          )}
          {!portfolio && !isMarket && (
            <button
              type="button"
              onClick={() => refresh()}
              disabled={!ticker || !!loading}
              title="Re-read the lake at its newest snapshot"
              aria-label="Refresh data from the lake"
              className="flex size-10 items-center justify-center rounded-md text-muted hover:bg-raised hover:text-fg disabled:opacity-40 sm:size-9"
            >
              <Icon name="refresh" className={cx('size-4', loading && 'animate-spin')} />
            </button>
          )}
          <ConfigJsonButton />
          <button
            type="button"
            onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}
            aria-label={`Switch to ${theme === 'dark' ? 'light' : 'dark'} theme`}
            title="Toggle theme"
            className="flex size-10 items-center justify-center rounded-md text-muted hover:bg-raised hover:text-fg sm:size-9"
          >
            <Icon name={theme === 'dark' ? 'sun' : 'moon'} className="size-4" />
          </button>
          <button
            type="button"
            onClick={() => setDrawer(true)}
            aria-label={`Runs (${nRuns})`}
            className="flex h-10 items-center gap-1.5 rounded-md border border-line px-2.5 text-sm text-fg hover:bg-raised sm:h-9"
          >
            <Icon name="history" className="size-4 text-muted" />
            <span className="hidden md:inline">Runs</span>
            {nRuns > 0 && <span className="rounded bg-raised px-1 text-[11px] text-muted tabular-nums">{nRuns}</span>}
          </button>
        </div>
      </div>
      {/* phones: the mode switch gets its own row */}
      <div className="flex items-center gap-2 border-t border-line px-3 py-1.5 sm:hidden">
        <div className="min-w-0 flex-1">
          <ModeSwitch />
        </div>
        <button
          type="button"
          onClick={openDescribe}
          aria-label="Describe a backtest"
          className="flex h-10 shrink-0 items-center gap-1.5 rounded-md border border-accent/40 bg-accent-soft px-3 text-[13px] font-medium text-fg"
        >
          <Icon name="spark" className="size-3.5 text-accent" />
          Describe
        </button>
      </div>
    </header>
  )
}
