import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Button, ErrorBox, Loading } from '../components/ui'
import { api, cached } from '../lib/api'
import { longDate, money, spct } from '../lib/format'
import { navigate, setQuery } from '../lib/router'
import { useAsync } from '../lib/useAsync'
import type { Compare, Context, Landing } from '../lib/types'
import { GoalGallery } from './AppHome'
import { Builder } from './Builder'
import { RunView, type Lens } from './RunView'

interface Step {
  key: string
  view: 'goals' | 'builder' | Lens
  target: string
  title: string
  body: ReactNode
}

/** /demo: a guided tour over the real showcase run, in the real result UI. Nothing here is mocked. */
export function Demo({ step: stepParam }: { step: number }) {
  const land = useAsync<Landing>('landing', () => cached('landing', api.landing))
  const id = land.data?.showcase?.id ?? null
  const ctx = useAsync<Context>(id, () => cached(`ctx:${id}`, () => api.context(id!)))
  const cmp = useAsync<Compare>(id, () => cached(`compare:${id}`, () => api.compare(id!)))
  const [trade, setTrade] = useState<number | null>(null)

  if (land.error) return <ErrorBox error={land.error} />
  if (!land.data || !ctx.data) return <Loading what="Loading the showcase run" />
  const s = land.data.showcase
  if (!s) return <ErrorBox error="The showcase run is not in this server's saved runs." />
  const c = ctx.data
  const ws = c.worst_stretch
  const wt = c.worst_trade
  const r = c.regime
  const steps: Step[] = [
    {
      key: 'goal', view: 'goals', target: 'goal', title: 'Start from a goal',
      body: <>Pick what you want your money to do. Here: keep owning SPY, but earn extra by selling one put a month. The card already shows that plan’s latest real result against SPY.</>,
    },
    {
      key: 'answers', view: 'builder', target: 'q2', title: 'Answer three questions',
      body: <>What you start with ({money(s.capital)} of SPY shares), what the options should do (sell a monthly put on top), and how careful to be. The showcase run also used portfolio margin and rolls; the builder keeps those choices simple.</>,
    },
    {
      key: 'premortem', view: 'builder', target: 'premortem', title: 'See what could go wrong first',
      body: <>Before anything runs, Optlab prices today’s trade from the latest close and checks how often a move past its break-even happened in SPY’s own history.</>,
    },
    {
      key: 'answer', view: 'answer', target: 'hero', title: 'The answer, against SPY',
      body: (
        <>
          {money(s.capital)} became <b>{money(s.final_equity)}</b> from {longDate(s.start)} to {longDate(s.end)}. Holding SPY instead:{' '}
          {money(s.bench_final)}. That is {money(s.vs_bench)} more, and it is a hypothetical backtest.
        </>
      ),
    },
    {
      key: 'stretch', view: 'answer', target: 'worst-stretch', title: 'The worst stretch, in dollars',
      body: ws?.peak_date ? (
        <>
          On the way it fell <b>{money(ws.dollars)}</b> ({spct(ws.pct, 1)}) from {longDate(ws.peak_date)} to {longDate(ws.trough_date)}. The badge below
          says what the window did not include: {r.bear_market ? 'it did include a bear market.' : 'no bear market yet.'}
        </>
      ) : (
        <>It never fell below a previous high.</>
      ),
    },
    {
      key: 'mood', view: 'breakdown', target: 'mood', title: 'How it did in each market mood',
      body: <>Breakdown groups every option trade by the VIX close on the day it opened, from calm to fearful. The rows add up to the total of all closed trades.</>,
    },
    {
      key: 'compare', view: 'compare', target: 'compare', title: 'Every version that was tested',
      body: cmp.data ? (
        <>
          {cmp.data.tested} versions of this plan were run and {cmp.data.beat_bench} beat SPY. Picking the best of many is partly luck, so the
          cloud matters more than the best dot.
        </>
      ) : (
        <>The other versions of this plan, return against drawdown.</>
      ),
    },
    {
      key: 'journal', view: 'audit', target: 'journal', title: 'Audit the worst trade',
      body: wt ? (
        <>
          Trade #{wt.id} lost <b>{money(wt.pnl, 2)}</b>. Its journal lists every fill and fee from the run; the rows sum to the trade’s P&amp;L to the
          cent.
        </>
      ) : (
        <>Every trade’s journal rows sum to its P&amp;L.</>
      ),
    },
  ]
  const i = Math.min(Math.max(stepParam, 0), steps.length - 1)
  const st = steps[i]
  const go = (n: number) => setQuery('step', String(n))
  const tradeShown = st.view === 'audit' ? (trade ?? wt?.id ?? null) : trade

  return (
    <div className="pb-64 sm:pb-56">
      <div className="mb-5 flex flex-wrap items-center justify-between gap-2">
        <div>
          <p className="text-sm font-semibold uppercase tracking-wider text-accent-ink">Product tour</p>
          <h1 className="text-2xl font-bold tracking-tight sm:text-3xl">One real plan, start to finish</h1>
        </div>
        <Button variant="secondary" onClick={() => navigate(`/app/run/${s.id}?lens=answer`)}>
          Exit to the run
        </Button>
      </div>
      {st.view === 'goals' && <GoalGallery highlight="index-plus-put" />}
      {st.view === 'builder' && (
        <Builder
          initial={{ start: 'shares', ticker: 'SPY', strategy: 'put_overlay', risk: 'balanced', capital: s.capital }}
          demo={{ label: 'Continue the tour', onContinue: () => go(i + 1) }}
        />
      )}
      {st.view !== 'goals' && st.view !== 'builder' && (
        <RunView id={s.id} lens={st.view} onLens={(l) => {
          const k = steps.findIndex((x) => x.view === l)
          if (k >= 0) go(k)
        }} trade={tradeShown} onTrade={setTrade} />
      )}
      <TourPanel step={i} total={steps.length} st={st} onBack={() => go(i - 1)} onNext={() => (i === steps.length - 1 ? navigate('/app/build') : go(i + 1))} />
    </div>
  )
}

function TourPanel({ step, total, st, onBack, onNext }: { step: number; total: number; st: Step; onBack: () => void; onNext: () => void }) {
  const [found, setFound] = useState(false)
  const head = useRef<HTMLHeadingElement>(null)
  // spotlight the step's target once it has rendered (data loads asynchronously)
  useEffect(() => {
    setFound(false)
    let el: Element | null = null
    let tries = 0
    const t = setInterval(() => {
      el = document.querySelector(`[data-tour="${st.target}"]`)
      tries += 1
      if (el || tries > 100) {
        clearInterval(t)
        if (el) {
          el.classList.add('tour-target')
          el.scrollIntoView({ block: 'center', behavior: 'smooth' })
          setFound(true)
        }
      }
    }, 100)
    return () => {
      clearInterval(t)
      document.querySelectorAll('.tour-target').forEach((x) => x.classList.remove('tour-target'))
    }
  }, [st.key, st.target])
  useEffect(() => {
    head.current?.focus()
  }, [st.key])
  useEffect(() => {
    const fn = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement | null)?.tagName
      if (tag === 'INPUT' || tag === 'SELECT' || tag === 'TEXTAREA') return
      if (e.key === 'ArrowRight') onNext()
      if (e.key === 'ArrowLeft' && step > 0) onBack()
    }
    window.addEventListener('keydown', fn)
    return () => window.removeEventListener('keydown', fn)
  }, [step, onNext, onBack])
  return (
    <div
      role="dialog"
      aria-modal="false"
      aria-labelledby="tour-title"
      className="fixed inset-x-0 bottom-0 z-50 border-t border-rule bg-white p-4 shadow-[0_-8px_30px_rgba(11,31,58,0.15)] sm:inset-x-auto sm:bottom-4 sm:right-4 sm:w-[26rem] sm:rounded-xl sm:border"
    >
      <div className="flex items-center justify-between gap-2">
        <p className="num text-xs font-semibold uppercase tracking-wider text-accent-ink">
          Step {step + 1} of {total}
        </p>
        <div className="flex gap-1" aria-hidden>
          {Array.from({ length: total }, (_, k) => (
            <span key={k} className={`h-1.5 w-4 rounded-full ${k <= step ? 'bg-accent' : 'bg-rule'}`} />
          ))}
        </div>
      </div>
      <h2 id="tour-title" ref={head} tabIndex={-1} className="mt-1 text-lg font-semibold outline-none">
        {st.title}
      </h2>
      <p className="mt-1 text-[15px] text-ink">{st.body}</p>
      {!found && <p className="mt-1 text-xs text-muted">Loading this part of the run…</p>}
      <div className="mt-3 flex gap-2">
        <Button variant="secondary" onClick={onBack} disabled={step === 0} className="flex-1">
          Back
        </Button>
        <Button onClick={onNext} className="flex-1">
          {step === total - 1 ? 'Build your own' : 'Next'}
        </Button>
      </div>
    </div>
  )
}
