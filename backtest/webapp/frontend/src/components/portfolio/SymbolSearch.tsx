import { useEffect, useId, useRef, useState } from 'react'
import { api } from '../../api'
import { useStore } from '../../store'
import type { SymbolInfo } from '../../types'
import { cx, Icon, Spinner } from '../ui'

const year = (d: string | null) => (d ? d.slice(0, 4) : '?')

/** Listing dates as "2016 → now" or "2017 → delisted 2019-10-02". */
export function listing(s: SymbolInfo): string {
  if (s.delisted_on) return `${year(s.first_price_date)} → delisted ${s.delisted_on}`
  return `${year(s.first_price_date)} → ${s.last_price_date ? 'now' : '?'}`
}

/**
 * Debounced autocomplete over /api/symbols. Arrow keys move, Enter picks, Escape closes. `exclude` greys out
 * symbols already held.
 */
export function SymbolSearch({
  onPick,
  placeholder = 'Add a symbol or company',
  exclude = [],
  label = 'Search symbols',
  compact,
}: {
  onPick: (s: SymbolInfo) => void
  placeholder?: string
  exclude?: string[]
  label?: string
  compact?: boolean
}) {
  const remember = useStore((s) => s.rememberSymbols)
  const [q, setQ] = useState('')
  const [items, setItems] = useState<SymbolInfo[]>([])
  const [open, setOpen] = useState(false)
  const [loading, setLoading] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [hi, setHi] = useState(0)
  const ctl = useRef<AbortController | null>(null)
  const listId = useId()

  useEffect(() => {
    const t = q.trim()
    if (!t) {
      setItems([])
      setLoading(false)
      return
    }
    setLoading(true)
    const timer = setTimeout(() => {
      ctl.current?.abort()
      const c = new AbortController()
      ctl.current = c
      api
        .symbols(t, 12, c.signal)
        .then((r) => {
          if (c.signal.aborted) return
          setItems(r)
          setErr(null)
          setHi(0)
          setLoading(false)
          remember(r)
        })
        .catch((e: Error) => {
          if (e.name === 'AbortError') return
          setErr(e.message)
          setItems([])
          setLoading(false)
        })
    }, 220)
    return () => clearTimeout(timer)
  }, [q, remember])

  const pick = (s: SymbolInfo) => {
    onPick(s)
    setQ('')
    setItems([])
    setOpen(false)
  }

  const show = open && q.trim().length > 0
  return (
    <div className="relative">
      <label
        className={cx(
          'flex items-center gap-2 rounded-md border border-line bg-panel-2 px-2.5 transition-colors focus-within:border-accent focus-within:ring-2 focus-within:ring-accent-soft',
          compact ? 'h-10 sm:h-8' : 'h-10 sm:h-9',
        )}
      >
        {loading ? <Spinner className="size-3.5 shrink-0 text-accent" /> : <Icon name="search" className="size-3.5 shrink-0 text-faint" />}
        <input
          role="combobox"
          aria-label={label}
          aria-expanded={show}
          aria-controls={listId}
          aria-autocomplete="list"
          value={q}
          placeholder={placeholder}
          spellCheck={false}
          autoComplete="off"
          onChange={(e) => {
            setQ(e.target.value)
            setOpen(true)
          }}
          onFocus={() => setOpen(true)}
          onBlur={() => setTimeout(() => setOpen(false), 150)}
          onKeyDown={(e) => {
            if (e.key === 'ArrowDown') {
              e.preventDefault()
              setHi((h) => Math.min(h + 1, items.length - 1))
            } else if (e.key === 'ArrowUp') {
              e.preventDefault()
              setHi((h) => Math.max(h - 1, 0))
            } else if (e.key === 'Enter' && !(e.metaKey || e.ctrlKey)) {
              e.preventDefault()
              const s = items[hi]
              if (s && !exclude.includes(s.symbol)) pick(s)
            } else if (e.key === 'Escape') {
              setOpen(false)
            }
          }}
          className="w-full min-w-0 bg-transparent text-sm text-fg placeholder:text-faint outline-none focus-visible:outline-none"
        />
      </label>
      {show && (
        <ul
          id={listId}
          role="listbox"
          className="fade-in absolute inset-x-0 top-full z-30 mt-1 max-h-80 overflow-y-auto rounded-lg border border-line-strong bg-panel py-1 shadow-card"
        >
          {err && <li className="px-3 py-2 text-xs text-neg">{err}</li>}
          {!err && !loading && items.length === 0 && <li className="px-3 py-2 text-xs text-muted">No symbol matches “{q.trim()}”.</li>}
          {items.map((s, i) => {
            const held = exclude.includes(s.symbol)
            return (
              <li key={s.symbol} role="option" aria-selected={i === hi} aria-disabled={held}>
                <button
                  type="button"
                  disabled={held}
                  onMouseDown={(e) => e.preventDefault()}
                  onMouseEnter={() => setHi(i)}
                  onClick={() => pick(s)}
                  className={cx(
                    'flex w-full min-w-0 items-start gap-2.5 px-3 py-2 text-left disabled:opacity-45',
                    i === hi && !held && 'bg-panel-2',
                  )}
                >
                  <span className="w-14 shrink-0 pt-px text-sm font-semibold text-fg">{s.symbol}</span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-[13px] text-fg">{s.name ?? '—'}</span>
                    <span className={cx('block truncate text-[11px]', s.delisted_on ? 'text-neg' : 'text-faint')}>
                      {listing(s)}
                      {held && <span className="text-faint"> · held</span>}
                    </span>
                  </span>
                  {s.has_options && (
                    <span className="mt-0.5 shrink-0 rounded bg-accent-soft px-1.5 py-px text-[10px] font-medium text-accent">options</span>
                  )}
                </button>
              </li>
            )
          })}
        </ul>
      )}
    </div>
  )
}
