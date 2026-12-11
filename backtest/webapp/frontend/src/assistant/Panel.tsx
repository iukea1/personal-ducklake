import { useEffect, type ReactNode } from 'react'
import { Banner, cx, Icon } from '../components/ui'
import { Describe } from './Describe'
import { Improve } from './Improve'
import { ktok, usd } from './fmt'
import { dailyCap, useAssistant } from './store'

export function AssistantPanel() {
  const open = useAssistant((s) => s.open)
  const view = useAssistant((s) => s.view)
  const close = useAssistant((s) => s.close)

  useEffect(() => {
    if (!open) return
    const fn = (e: KeyboardEvent) => e.key === 'Escape' && close()
    window.addEventListener('keydown', fn)
    return () => window.removeEventListener('keydown', fn)
  }, [open, close])

  // the page behind a full-screen phone sheet should not scroll
  useEffect(() => {
    if (!open) return
    const prev = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      document.body.style.overflow = prev
    }
  }, [open])

  return (
    <div className={cx('fixed inset-0 z-50', !open && 'pointer-events-none')} aria-hidden={!open}>
      <div
        className={cx('absolute inset-0 bg-black/50 transition-opacity duration-200', open ? 'opacity-100' : 'opacity-0')}
        onClick={close}
      />
      <aside
        role="dialog"
        aria-modal="true"
        data-assistant=""
        aria-label={view === 'describe' ? 'Describe a backtest' : 'Improve vs SPY'}
        inert={!open}
        className={cx(
          'absolute top-0 right-0 bottom-0 flex w-full flex-col bg-panel shadow-card transition-[transform,max-width] duration-200 ease-out sm:border-l sm:border-line',
          view === 'improve' ? 'sm:max-w-[820px]' : 'sm:max-w-[540px]',
          open ? 'translate-x-0' : 'translate-x-full',
        )}
      >
        <div className="flex h-14 shrink-0 items-center gap-2 border-b border-line pr-2 pl-4">
          <Icon name="spark" className="size-4 shrink-0 text-accent" />
          <h2 className="min-w-0 truncate text-sm font-semibold text-fg">
            {view === 'describe' ? 'Describe a backtest' : 'Improve vs SPY'}
          </h2>
          <UsagePill />
          <button
            type="button"
            onClick={close}
            aria-label="Close assistant"
            className="ml-auto flex size-10 shrink-0 items-center justify-center rounded-md text-muted hover:bg-raised hover:text-fg"
          >
            <Icon name="close" />
          </button>
        </div>
        {view === 'describe' ? <Describe /> : <Improve />}
      </aside>
    </div>
  )
}

/** Today's model calls, tokens and estimated cost. Turns amber at the daily cap. */
function UsagePill() {
  const status = useAssistant((s) => s.status)
  const capHit = useAssistant((s) => s.capHit)
  if (!status) return null
  const u = status.usage_today ?? {}
  const tokens = (u.input_tokens ?? 0) + (u.output_tokens ?? 0)
  const cap = dailyCap(status)
  const title = [
    `Today: ${u.calls ?? 0} model call${u.calls === 1 ? '' : 's'}`,
    `${(u.input_tokens ?? 0).toLocaleString()} in / ${(u.output_tokens ?? 0).toLocaleString()} out tokens`,
    `est. ${usd(u.est_cost_usd)}`,
    cap ? `daily cap ${cap.toLocaleString()} tokens` : null,
    status.model ? `model ${status.model}` : null,
  ]
    .filter(Boolean)
    .join(' · ')
  return (
    <span
      title={title}
      className={cx(
        'ml-1 inline-flex h-6 shrink-0 items-center gap-1 rounded-full border px-2 text-[11px] whitespace-nowrap tabular-nums',
        capHit ? 'border-warn/40 bg-warn/10 text-warn' : 'border-line bg-panel-2 text-faint',
      )}
    >
      <span className="hidden min-[400px]:inline">
        {u.calls ?? 0} call{u.calls === 1 ? '' : 's'} ·
      </span>
      <span>
        {ktok(tokens)}
        {cap ? `/${ktok(cap)}` : ''} tok
      </span>
      <span>· {usd(u.est_cost_usd)}</span>
    </span>
  )
}

/** Shown in either view once today's token budget is spent. */
export function CapNotice() {
  const capHit = useAssistant((s) => s.capHit)
  const status = useAssistant((s) => s.status)
  if (!capHit) return null
  const cap = dailyCap(status)
  return (
    <Banner>
      <span className="font-medium">Today's AI budget is used up</span>
      {cap ? ` (${ktok(cap)} tokens)` : ''}. Describing in plain English, AI ideas and Explain pause until tomorrow.
      The question cards, the playbook and the ranking still work.
    </Banner>
  )
}

/** Scrolling body + sticky action bar, shared by both views. */
export function PanelLayout({ children, footer }: { children: ReactNode; footer?: ReactNode }) {
  return (
    <>
      <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
        <div className="flex flex-col gap-4 p-4">{children}</div>
      </div>
      {footer && (
        <div className="flex shrink-0 items-center gap-2 border-t border-line bg-panel px-4 pt-3 pb-[max(0.75rem,env(safe-area-inset-bottom))]">
          {footer}
        </div>
      )}
    </>
  )
}

export function SectionTitle({ children, right }: { children: ReactNode; right?: ReactNode }) {
  return (
    <div className="flex items-baseline justify-between gap-2">
      <h3 className="text-[11px] font-semibold tracking-wide text-faint uppercase">{children}</h3>
      {right}
    </div>
  )
}
