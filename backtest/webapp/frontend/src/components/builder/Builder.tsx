import { useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { useStore } from '../../store'
import { cx } from '../ui'
import { useCfg } from './cfg'
import { optionSteps, stepSummary, useOptionsDirty, useStructure, type StepDef } from './Steps'

function DirtyDot({ on }: { on?: boolean }) {
  if (!on) return null
  return (
    <span
      className="inline-block size-1.5 shrink-0 rounded-full bg-accent align-middle"
      title="Changed from the defaults"
      aria-label="changed from the defaults"
    />
  )
}

/** Left/Right (and Home/End) move between tabs, as in a WAI-ARIA tablist. */
function tabKeys(e: KeyboardEvent, steps: StepDef[], active: string, go: (id: string) => void) {
  const i = steps.findIndex((s) => s.id === active)
  const j =
    e.key === 'ArrowRight' ? (i + 1) % steps.length
    : e.key === 'ArrowLeft' ? (i - 1 + steps.length) % steps.length
    : e.key === 'Home' ? 0
    : e.key === 'End' ? steps.length - 1
    : -1
  if (j < 0) return
  e.preventDefault()
  go(steps[j].id)
  ;(e.currentTarget.querySelector(`[data-step="${steps[j].id}"]`) as HTMLElement | null)?.focus()
}

/**
 * Desktop: the steps as a compact tab rail (title, summary, a dot when the step differs from the defaults) with one
 * step's form below. The active tab is remembered under `storageKey`. (Named for the accordion it replaced.)
 */
export function BuilderAccordion({
  steps,
  summary,
  storageKey,
  defaultOpen,
  dirty,
}: {
  steps: StepDef[]
  summary: (id: string) => string
  storageKey: string
  defaultOpen: string[]
  dirty?: (id: string) => boolean
}) {
  const key = `${storageKey}.tab`
  const [active, setActiveRaw] = useState<string>(() => {
    try {
      const v = JSON.parse(localStorage.getItem(key) ?? 'null') as string | null
      if (v && steps.some((s) => s.id === v)) return v
    } catch {
      /* ignore */
    }
    return defaultOpen[0] ?? steps[0]?.id
  })
  const panel = useRef<HTMLDivElement>(null)
  const setActive = (id: string) => {
    setActiveRaw(id)
    try {
      localStorage.setItem(key, JSON.stringify(id))
    } catch {
      /* ignore */
    }
    // a new tab starts at its top (the rail stays sticky above it)
    const scroller = panel.current?.closest('.overflow-y-auto')
    if (scroller) scroller.scrollTop = 0
  }
  const idx = Math.max(0, steps.findIndex((s) => s.id === active))
  const step = steps[idx]
  if (!step) return null
  const Step = step.C
  return (
    <div ref={panel} className="flex min-h-full flex-col">
      <div
        role="tablist"
        aria-label="Builder steps"
        onKeyDown={(e) => tabKeys(e, steps, step.id, setActive)}
        className="sticky top-0 z-10 grid grid-cols-3 gap-1.5 border-b border-line bg-panel/95 p-2.5 backdrop-blur"
      >
        {steps.map((s, i) => {
          const on = s.id === step.id
          return (
            <button
              key={s.id}
              data-step={s.id}
              type="button"
              role="tab"
              id={`step-tab-${s.id}`}
              aria-selected={on}
              aria-controls="builder-step-panel"
              tabIndex={on ? 0 : -1}
              onClick={() => setActive(s.id)}
              title={summary(s.id)}
              className={cx(
                'flex min-h-12 min-w-0 flex-col justify-center rounded-lg border px-2.5 py-1.5 text-left transition-colors duration-150',
                on ? 'border-accent bg-accent-soft' : 'border-line bg-panel-2 hover:border-line-strong',
              )}
            >
              <span className="flex items-center gap-1.5">
                <span className={cx('text-[11px] tabular-nums', on ? 'text-accent' : 'text-faint')}>{i + 1}</span>
                <span className="truncate text-[12.5px] font-semibold text-fg">{s.short}</span>
                <span className="ml-auto flex pl-1">
                  <DirtyDot on={dirty?.(s.id)} />
                </span>
              </span>
              <span className="truncate text-[11px] leading-tight text-faint">{summary(s.id) || '—'}</span>
            </button>
          )
        })}
      </div>
      <div
        id="builder-step-panel"
        role="tabpanel"
        aria-labelledby={`step-tab-${step.id}`}
        className="@container fade-in flex-1 px-4 pt-4 pb-6"
        key={step.id}
      >
        <h2 className="mb-4 flex items-baseline gap-2 text-base font-semibold text-fg">
          <span className="text-faint">{idx + 1}.</span>
          {step.title}
        </h2>
        <Step />
        <div className="mt-6 flex justify-between border-t border-line pt-3">
          <button
            type="button"
            disabled={idx === 0}
            onClick={() => setActive(steps[idx - 1].id)}
            className="min-h-9 rounded-md px-2 text-sm text-muted hover:text-fg disabled:invisible"
          >
            ← {idx > 0 && steps[idx - 1].title}
          </button>
          <button
            type="button"
            disabled={idx === steps.length - 1}
            onClick={() => setActive(steps[idx + 1].id)}
            className="min-h-9 rounded-md px-2 text-sm text-accent hover:bg-accent-soft disabled:invisible"
          >
            {idx < steps.length - 1 && steps[idx + 1].title} →
          </button>
        </div>
      </div>
    </div>
  )
}

/**
 * Phone / tablet: a horizontally scrollable step bar showing one step at a time. `nested` is the compact form
 * used inside another step (the options overlay in Portfolio mode), on every screen size.
 */
export function BuilderTabs({
  steps,
  summary,
  nested,
  dirty,
}: {
  steps: StepDef[]
  summary: (id: string) => string
  nested?: boolean
  dirty?: (id: string) => boolean
}) {
  const [active, setActive] = useState<string>(steps[0].id)
  const bar = useRef<HTMLDivElement>(null)
  const mounted = useRef(false)
  useEffect(() => {
    // scroll the bar only on a real change: on mount it would also scroll the page
    if (!mounted.current) {
      mounted.current = true
      return
    }
    const b = bar.current
    const el = b?.querySelector<HTMLElement>(`[data-step="${active}"]`)
    if (b && el) b.scrollTo({ left: el.offsetLeft - (b.clientWidth - el.clientWidth) / 2, behavior: 'smooth' })
  }, [active])
  const idx = Math.max(0, steps.findIndex((s) => s.id === active))
  const Step = steps[idx].C
  return (
    <div>
      <div
        ref={bar}
        role="tablist"
        aria-label={nested ? 'Overlay steps' : 'Builder steps'}
        onKeyDown={(e) => tabKeys(e, steps, steps[idx].id, setActive)}
        className={cx(
          'relative flex snap-x gap-1.5 overflow-x-auto no-scrollbar',
          nested ? '-mx-1 px-1 pb-1' : 'border-b border-line px-3 py-2',
        )}
      >
        {steps.map((s, i) => (
          <button
            key={s.id}
            data-step={s.id}
            type="button"
            role="tab"
            aria-selected={s.id === active}
            tabIndex={s.id === steps[idx].id ? 0 : -1}
            onClick={() => setActive(s.id)}
            className={cx(
              'flex shrink-0 snap-start flex-col justify-center rounded-lg border px-3 text-left transition-colors',
              nested ? 'min-h-10 max-w-[9.5rem]' : 'min-h-11 max-w-[11rem]',
              s.id === active ? 'border-accent bg-accent-soft' : 'border-line bg-panel-2',
            )}
          >
            <span className={cx('flex items-center gap-1 font-semibold text-fg', nested ? 'text-[11.5px]' : 'text-[12px]')}>
              <span className="mr-0.5 text-faint">{nested ? String.fromCharCode(97 + i) : i + 1}</span>
              {s.short}
              <DirtyDot on={dirty?.(s.id)} />
            </span>
            <span className="truncate text-[10.5px] text-faint">{summary(s.id)}</span>
          </button>
        ))}
      </div>
      <div className={cx('@container', nested ? 'pt-3' : 'px-4 pt-4 pb-3')} role="tabpanel">
        {!nested && (
          <div className="mb-3 text-base font-semibold text-fg">
            <span className="mr-1.5 text-faint">{idx + 1}.</span>
            {steps[idx].title}
          </div>
        )}
        <Step key={active} />
        <div className={cx('flex justify-between', nested ? 'mt-3' : 'mt-5')}>
          <button
            type="button"
            disabled={idx === 0}
            onClick={() => setActive(steps[idx - 1].id)}
            className="min-h-10 rounded-md px-2 text-sm text-muted disabled:invisible"
          >
            ← {idx > 0 && steps[idx - 1].short}
          </button>
          <button
            type="button"
            disabled={idx === steps.length - 1}
            onClick={() => setActive(steps[idx + 1].id)}
            className="min-h-10 rounded-md px-2 text-sm text-accent disabled:invisible"
          >
            {idx < steps.length - 1 && steps[idx + 1].short} →
          </button>
        </div>
      </div>
    </div>
  )
}

/** Summary line per options step, for whichever config the surrounding provider edits. */
export function useOptionsSummary(): (id: string) => string {
  const { c, scope } = useCfg()
  const st = useStructure()
  return (id) => stepSummary(id, c, st, scope)
}

export function OptionsAccordion() {
  const summary = useOptionsSummary()
  const dirty = useOptionsDirty()
  return (
    <BuilderAccordion steps={optionSteps()} summary={summary} dirty={dirty} storageKey="optlab.openSteps"
      defaultOpen={['strategy']} />
  )
}

export function OptionsTabs({ nested }: { nested?: boolean }) {
  const summary = useOptionsSummary()
  const dirty = useOptionsDirty()
  const config = useStore((s) => s.config)
  if (!config) return null
  return <BuilderTabs steps={optionSteps()} summary={summary} nested={nested} dirty={dirty} />
}
