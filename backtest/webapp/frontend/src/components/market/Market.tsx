/* The Market section shell: a tab strip over the tabs in tabs/registry.ts, deep-linkable as #/market/<tab>
   (#/market opens Today, the default tab). Each tab fetches its own GET /api/market/<tab> when first opened (tabStore.ts).
   Adding a panel never touches this file: it goes in its tab's file (see kit.tsx). */
import { useEffect, useRef, useState } from 'react'
import { cx } from '../ui'
import { MARKET_TABS } from './tabs/registry'
import { type MarketTabId, MARKET_TAB_IDS, tabHref, useMarketTabs } from './tabStore'

function tabFromHash(): MarketTabId {
  const [mode, sub] = window.location.hash.replace(/^#\/?/, '').split('/')
  if (mode !== 'market') return useMarketTabs.getState().active
  return (MARKET_TAB_IDS as readonly string[]).includes(sub) ? (sub as MarketTabId) : 'today'
}

export function MarketView() {
  const [tab, setTab] = useState<MarketTabId>(tabFromHash)
  const setActive = useMarketTabs((s) => s.setActive)
  const strip = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const fn = () => setTab(tabFromHash())
    window.addEventListener('hashchange', fn)
    return () => window.removeEventListener('hashchange', fn)
  }, [])

  useEffect(() => {
    setActive(tab)
    // keep the active tab visible in the scrollable strip (phones)
    strip.current?.querySelector<HTMLElement>(`[data-tab="${tab}"]`)?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }, [tab, setActive])

  const def = MARKET_TABS.find((t) => t.id === tab) ?? MARKET_TABS[0]
  const Body = def.Component

  return (
    <div className="mx-auto flex max-w-[1400px] flex-col gap-5">
      <div
        ref={strip}
        role="tablist"
        aria-label="Market tabs"
        className="no-scrollbar -mx-3 flex gap-1 overflow-x-auto border-b border-line px-3 sm:mx-0 sm:px-0"
      >
        {MARKET_TABS.map((t) => {
          const on = t.id === tab
          return (
            <a
              key={t.id}
              data-tab={t.id}
              role="tab"
              aria-selected={on}
              aria-controls="market-tabpanel"
              href={tabHref(t.id)}
              title={t.blurb}
              onClick={() => window.scrollTo({ top: 0 })}
              className={cx(
                '-mb-px inline-flex min-h-10 shrink-0 items-center border-b-2 px-3 text-[13px] whitespace-nowrap transition-colors duration-150 sm:min-h-9',
                on ? 'border-accent font-medium text-fg' : 'border-transparent text-muted hover:border-line-strong hover:text-fg',
              )}
            >
              {t.label}
            </a>
          )
        })}
      </div>
      <div id="market-tabpanel" role="tabpanel" aria-label={def.label} key={tab} className="fade-in flex flex-col gap-5">
        <Body />
      </div>
    </div>
  )
}
