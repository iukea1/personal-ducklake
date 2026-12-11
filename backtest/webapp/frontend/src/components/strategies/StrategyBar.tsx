import { useState } from 'react'
import { useStore } from '../../store'
import { useTweak } from '../../tweakStore'
import type { Mode } from '../../types'
import { cx, Icon } from '../ui'
import { SaveStrategy } from './SaveStrategy'
import { StartFrom } from './StartFrom'

/** The builder's top strip: "Start from" (presets, saved strategies, recent runs) and "Save as strategy". */
export function StrategyBar() {
  const appMode = useStore((s) => s.mode)
  const mode: Mode = appMode === 'portfolio' ? 'portfolio' : 'options'
  const from = useTweak((s) => s.startedFrom[mode])
  const [open, setOpen] = useState<'start' | 'save' | null>(null)
  const toggle = (p: 'start' | 'save') => setOpen(open === p ? null : p)
  return (
    <div className="border-b border-line bg-panel">
      <div className="flex items-center gap-1 px-3 py-1.5">
        <button
          type="button"
          onClick={() => toggle('start')}
          aria-expanded={open === 'start'}
          className={cx(
            'inline-flex min-h-9 min-w-0 flex-1 items-center gap-1.5 rounded-md px-2 text-left text-xs hover:bg-panel-2',
            open === 'start' && 'bg-panel-2',
          )}
        >
          <span className="shrink-0 text-faint">Start from</span>
          <span className="min-w-0 truncate font-medium text-fg">{from?.name ?? 'a preset, strategy or run'}</span>
          <Icon name="chev" className={cx('ml-auto size-3.5 shrink-0 text-faint transition-transform', open === 'start' && 'rotate-180')} />
        </button>
        <button
          type="button"
          onClick={() => toggle('save')}
          aria-expanded={open === 'save'}
          className={cx(
            'inline-flex min-h-9 shrink-0 items-center gap-1 rounded-md px-2.5 text-xs text-accent hover:bg-accent-soft',
            open === 'save' && 'bg-accent-soft',
          )}
          title="Save the builder's settings as a strategy"
        >
          <Icon name="plus" className="size-3.5" /> Save
        </button>
      </div>
      {open && (
        <div className="fade-in max-h-[60vh] overflow-y-auto border-t border-line px-3 pt-2.5 pb-3">
          {open === 'start' ? (
            <StartFrom mode={mode} onDone={() => setOpen(null)} />
          ) : (
            <SaveStrategy mode={mode} onDone={() => setOpen(null)} />
          )}
        </div>
      )}
    </div>
  )
}
