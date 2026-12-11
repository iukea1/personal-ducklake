/* The Market tab registry: the one list of tabs (order = the tab strip). Every tab is registered already; a new
   panel goes inside its tab's file, so this file and Market.tsx need no edits. Deep links: #/market/<id>
   (#/market alone opens Today, the first tab). Server side, the same ids map to optlab/market_<id>.py. */
import type { ComponentType } from 'react'
import type { MarketTabId } from '../tabStore'
export { tabHref } from '../tabStore'
import Breadth from './Breadth'
import Equities from './Equities'
import Events from './Events'
import Ideas from './Ideas'
import Options from './Options'
import Overview from './Overview'
import Sentiment from './Sentiment'
import Today from './Today'
import Volatility from './Volatility'

export interface MarketTabDef {
  id: MarketTabId
  label: string
  /** one line for the overview's headline row and the tab's tooltip */
  blurb: string
  Component: ComponentType
}

export const MARKET_TABS: MarketTabDef[] = [
  { id: 'today', label: 'Today', blurb: 'Regime with percentiles, what changed, and the study-backed Signals box', Component: Today },
  { id: 'overview', label: 'Overview', blurb: 'Market state, key gauges and what happened next in similar conditions', Component: Overview },
  { id: 'ideas', label: 'Ideas', blurb: 'Trade cards for the holdings screener: flags, similar setups, backtest', Component: Ideas },
  { id: 'equities', label: 'Equities', blurb: 'Indexes, sectors, styles and cross-asset ETFs', Component: Equities },
  { id: 'breadth', label: 'Breadth', blurb: 'How many stocks take part in the move', Component: Breadth },
  { id: 'volatility', label: 'Volatility', blurb: 'VIX term structure, implied vs realized, vol of vol', Component: Volatility },
  { id: 'options', label: 'Options', blurb: 'IV-rank breadth across optionable names', Component: Options },
  { id: 'events', label: 'Rates & events', blurb: 'Treasury curve and scheduled macro releases', Component: Events },
  { id: 'sentiment', label: 'Sentiment', blurb: 'Insiders, analysts and the news flow', Component: Sentiment },
]
