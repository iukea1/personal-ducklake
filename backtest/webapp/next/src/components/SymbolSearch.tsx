import { useEffect, useRef, useState } from 'react'
import { api } from '../lib/api'
import { monthYear } from '../lib/format'
import type { SymbolHit } from '../lib/types'

/**
 * Symbol search over the whole lake (GET /api/symbols?q=…&indexes=true): a combobox with a listbox of matches.
 * Typing a symbol and pressing Enter (or leaving the field) picks it as typed; the lake decides if it exists.
 */
export function SymbolSearch({
  id,
  label,
  value,
  onPick,
  hint,
  indexes = true,
  compact = false,
}: {
  id: string
  label: string
  value: string
  onPick: (symbol: string, hit: SymbolHit | null) => void
  hint?: string
  indexes?: boolean
  compact?: boolean
}) {
  const [text, setText] = useState(value)
  const [hits, setHits] = useState<SymbolHit[]>([])
  const [open, setOpen] = useState(false)
  const [active, setActive] = useState(-1)
  const [busy, setBusy] = useState(false)
  const ctl = useRef<AbortController | null>(null)
  const typed = useRef(false)
  useEffect(() => {
    setText(value)
  }, [value])
  useEffect(() => {
    const q = text.trim()
    if (!typed.current || !q) {
      setHits([])
      return
    }
    const h = setTimeout(() => {
      ctl.current?.abort()
      const c = new AbortController()
      ctl.current = c
      setBusy(true)
      api.search(q, c.signal).then(
        (r) => {
          setHits(indexes ? r : r.filter((x) => !x.note))
          setActive(-1)
          setBusy(false)
        },
        (e: Error) => {
          if (e.name !== 'AbortError') setBusy(false)
        },
      )
    }, 220)
    return () => clearTimeout(h)
  }, [text, indexes])

  const pick = (sym: string, hit: SymbolHit | null) => {
    const s = sym.trim().toUpperCase()
    typed.current = false
    setOpen(false)
    setHits([])
    setText(s)
    if (s && s !== value) onPick(s, hit)
  }
  const listId = `${id}-list`
  const show = open && hits.length > 0
  return (
    <div className="relative">
      {!compact && (
        <label htmlFor={id} className="mb-1 block text-sm font-semibold text-ink">
          {label}
        </label>
      )}
      <input
        id={id}
        role="combobox"
        aria-expanded={show}
        aria-controls={listId}
        aria-autocomplete="list"
        aria-label={compact ? label : undefined}
        aria-activedescendant={show && active >= 0 ? `${listId}-${active}` : undefined}
        value={text}
        autoComplete="off"
        spellCheck={false}
        placeholder="Search a symbol or name"
        onChange={(e) => {
          typed.current = true
          setText(e.target.value)
          setOpen(true)
        }}
        onFocus={() => hits.length && setOpen(true)}
        onBlur={() => setTimeout(() => {
          setOpen(false)
          // a bare symbol typed and left: take it as typed (names are only picked from the list)
          const t = text.trim().toUpperCase()
          if (typed.current && /^[A-Z][A-Z0-9.\-]{0,9}$/.test(t)) pick(t, hits.find((x) => x.symbol === t) ?? null)
        }, 150)}
        onKeyDown={(e) => {
          if (e.key === 'ArrowDown') {
            e.preventDefault()
            setOpen(true)
            setActive((a) => Math.min(hits.length - 1, a + 1))
          } else if (e.key === 'ArrowUp') {
            e.preventDefault()
            setActive((a) => Math.max(0, a - 1))
          } else if (e.key === 'Enter') {
            e.preventDefault()
            if (show && active >= 0) pick(hits[active].symbol, hits[active])
            else {
              const t = text.trim().toUpperCase()
              const exact = hits.find((x) => x.symbol === t)
              if (exact || /^[A-Z][A-Z0-9.\-]{0,9}$/.test(t)) pick(t, exact ?? null)
            }
          } else if (e.key === 'Escape') {
            setOpen(false)
            setText(value)
            typed.current = false
          }
        }}
        className="block min-h-11 w-full rounded-lg border border-rule bg-white px-3 text-[15px] uppercase text-ink outline-none placeholder:normal-case placeholder:text-muted focus:border-accent"
      />
      {busy && <span className="sr-only" role="status">Searching</span>}
      {show && (
        <ul
          id={listId}
          role="listbox"
          aria-label={`${label} matches`}
          className="absolute left-0 right-0 z-40 mt-1 max-h-80 overflow-y-auto rounded-lg border border-rule bg-white py-1 shadow-lg"
        >
          {hits.map((h, i) => (
            <li
              key={h.symbol}
              id={`${listId}-${i}`}
              role="option"
              aria-selected={i === active}
              aria-label={`${h.symbol}: ${h.name || 'no name'}. ${rangeText(h)}${h.has_options ? '. Has options' : ''}`}
              onMouseDown={(e) => {
                e.preventDefault()
                pick(h.symbol, h)
              }}
              className={`flex min-h-11 cursor-pointer items-center gap-3 px-3 py-1.5 ${i === active ? 'bg-accent-soft' : 'hover:bg-soft'}`}
            >
              <span className="w-16 shrink-0 font-bold text-ink">{h.symbol}</span>
              <span className="min-w-0 flex-1">
                <span className="block truncate text-sm text-ink">{h.name || '—'}</span>
                <span className="num block text-xs text-muted">{rangeText(h)}</span>
              </span>
              {h.has_options && (
                <span className="shrink-0 rounded-md bg-accent-soft px-1.5 py-0.5 text-[11px] font-semibold text-accent-ink">options</span>
              )}
            </li>
          ))}
        </ul>
      )}
      {hint && <p className="mt-1 text-xs text-muted">{hint}</p>}
    </div>
  )
}

function rangeText(h: SymbolHit): string {
  if (h.note) return `Index · options from ${monthYear(h.options_start)}`
  if (!h.first_price_date) return 'No prices in the lake'
  const end = h.delisted_on ? `delisted ${monthYear(h.delisted_on)}` : monthYear(h.last_price_date)
  return `Prices ${monthYear(h.first_price_date)} to ${end}`
}
