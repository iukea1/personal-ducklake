import { useEffect, useRef } from 'react'
import { useStore } from './store'
import { TopBar } from './components/TopBar'
import { OptionsAccordion, OptionsTabs } from './components/builder/Builder'
import { BuilderAside } from './components/builder/Panel'
import { RunButton } from './components/RunButton'
import { PreviewCard } from './components/Preview'
import { Results } from './components/results/Results'
import { RunsDrawer } from './components/RunsDrawer'
import { PfAccordion, PfTabs } from './components/portfolio/PfSteps'
import { SnapshotCard } from './components/portfolio/Snapshot'
import { PfResults } from './components/portfolio/PfResults'
import { Banner, Button, Spinner } from './components/ui'
import { AssistantPanel } from './assistant/Panel'
import { MarketView } from './components/market/Market'
import { BaselineBar } from './components/tweak/BaselineBar' // tweak loop
import { StrategyBar } from './components/strategies/StrategyBar' // saved strategies

export default function App() {
  const meta = useStore((s) => s.meta)
  const metaError = useStore((s) => s.metaError)
  const config = useStore((s) => s.config)
  const pf = useStore((s) => s.pf)
  const mode = useStore((s) => s.mode)
  const init = useStore((s) => s.init)
  const running = useStore((s) => (s.mode === 'portfolio' ? s.pfRunning : s.running))
  const runId = useStore((s) => (s.mode === 'portfolio' ? s.pfRun?.id : s.run?.id))
  const resultsRef = useRef<HTMLDivElement>(null)
  const wasRunning = useRef(false)

  useEffect(() => {
    void init()
  }, [init])

  // Cmd/Ctrl+Enter runs the active mode from anywhere
  useEffect(() => {
    const fn = (e: KeyboardEvent) => {
      if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) {
        e.preventDefault()
        ;(document.activeElement as HTMLElement | null)?.blur?.()
        setTimeout(() => void useStore.getState().runActive(), 0)
      }
    }
    window.addEventListener('keydown', fn)
    return () => window.removeEventListener('keydown', fn)
  }, [])

  // single-column layouts: bring the results into view when a run starts and when it lands
  useEffect(() => {
    const narrow = window.matchMedia('(max-width: 1023px)').matches
    if (narrow && (running || wasRunning.current)) {
      resultsRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    }
    wasRunning.current = running
  }, [running, runId])

  if (!meta || !config) {
    return (
      <div className="flex min-h-dvh flex-col">
        <TopBar />
        <div className="flex flex-1 items-center justify-center p-6">
          {metaError ? (
            <div className="flex max-w-md flex-col items-center gap-3">
              <Banner tone="error">Could not load Optlab: {metaError}</Banner>
              <Button onClick={() => init()}>Retry</Button>
            </div>
          ) : (
            <div className="flex items-center gap-2 text-sm text-muted">
              <Spinner className="size-4 text-accent" /> Connecting…
            </div>
          )}
        </div>
      </div>
    )
  }

  if (mode === 'market') {
    return (
      <div className="flex min-h-dvh flex-col">
        <TopBar />
        <main className="min-w-0 flex-1 px-3 pt-4 pb-10 sm:px-4 lg:px-6 lg:pt-5">
          <MarketView />
        </main>
        <RunsDrawer />
        <AssistantPanel />
      </div>
    )
  }

  const portfolio = mode === 'portfolio' && !!pf

  return (
    <div className="flex min-h-dvh flex-col">
      <TopBar />
      <div className="flex-1 lg:flex lg:h-[calc(100dvh-3.5rem)] lg:flex-none">
        <BuilderAside>
          <StrategyBar />
          <div className="min-h-0 flex-1 overflow-y-auto" key={mode}>
            {portfolio ? <PfAccordion /> : <OptionsAccordion />}
          </div>
          <div className="shrink-0 border-t border-line bg-panel p-3">
            <RunButton />
          </div>
        </BuilderAside>

        <div className="border-b border-line bg-panel lg:hidden" key={`tabs-${mode}`}>
          <StrategyBar />
          {portfolio ? <PfTabs /> : <OptionsTabs />}
        </div>

        <main className="min-w-0 flex-1 px-3 pt-4 pb-28 sm:px-4 lg:overflow-y-auto lg:px-6 lg:pt-5 lg:pb-10">
          <div className="mx-auto flex max-w-[1400px] flex-col gap-5">
            <BaselineBar mode={portfolio ? 'portfolio' : 'options'} />
            {portfolio ? <SnapshotCard /> : <PreviewCard />}
            <div ref={resultsRef} className="scroll-mt-28 sm:scroll-mt-16">
              {portfolio ? <PfResults /> : <Results />}
            </div>
          </div>
        </main>
      </div>

      <div className="fixed inset-x-0 bottom-0 z-40 border-t border-line bg-panel/95 px-3 pt-2.5 pb-[max(0.625rem,env(safe-area-inset-bottom))] backdrop-blur lg:hidden">
        <RunButton compact />
      </div>
      <RunsDrawer />
      <AssistantPanel />
    </div>
  )
}
