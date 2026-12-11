import { create } from 'zustand'
import { useStore } from '../../store'

/** A request to open the Journal tab on one trade (from the Trades tab), consumed by JournalTab. */
export type JournalFocus = {
  runId: string
  pid: number | null
  date: string
  exit?: string | null
  kind?: string // anatomy tab: a row-kind filter (journal `kind` param) shown as its own chip
  label?: string // anatomy tab
}

export const useJournalFocus = create<{ focus: JournalFocus | null; set: (f: JournalFocus | null) => void }>((set) => ({
  focus: null,
  set: (focus) => set({ focus }),
}))

/** Switch the results view of `kind` to its Journal tab, scrolled to the trade's entry. */
export function openTradeJournal(kind: 'options' | 'portfolio', f: JournalFocus) {
  useJournalFocus.getState().set(f)
  if (kind === 'portfolio') useStore.getState().setPfTab('journal')
  else useStore.getState().setTab('journal')
}
