import type { BaseRun, Trade } from '../../types'
import { Icon } from '../ui'
import { openTradeJournal } from './focus'

/** "Open in journal": the Journal tab on this trade's entry session, filtered to its rows. */
export function TradeJournalLink({ run, t }: { run: BaseRun; t: Trade }) {
  const kind = (run as { kind?: string }).kind === 'portfolio' ? 'portfolio' : 'options'
  return (
    <button
      type="button"
      onClick={(e) => {
        e.stopPropagation()
        openTradeJournal(kind, { runId: run.id, pid: t.id, date: t.entry_date, exit: t.exit_date })
      }}
      className="mt-2 inline-flex min-h-9 items-center gap-1.5 text-xs text-accent hover:underline sm:min-h-7"
    >
      <Icon name="open" className="size-3.5" /> Open trade #{t.id} in the journal (fills, prices, sources)
    </button>
  )
}
