import { createContext, useContext, type ReactNode } from 'react'
import { Label, NumInput, Segmented, type Overrides } from './form'
import { Note } from './ui'
import type { Binding, FieldMeta } from '../lib/fields'
import { longDate, monthYear } from '../lib/format'
import type { Bounds, Meta } from '../lib/types'

/**
 * Bespoke widgets of the advanced builder: the ones /api/meta marks `custom` (structure picker, DTE window, range
 * guards, macro events) and the UI-only notes (`@name` section items). Everything else renders generically.
 */

export interface BuilderEnv {
  meta: Meta
  bounds: Bounds
  /** portfolio holdings (overlay scope widgets read them) */
  holdings: { symbol: string; weight: number }[]
}
export const EnvCtx = createContext<BuilderEnv | null>(null)
export function useEnv(): BuilderEnv {
  const e = useContext(EnvCtx)
  if (!e) throw new Error('EnvCtx missing')
  return e
}

export const isBox = (s: unknown) => typeof s === 'string' && s.endsWith('box spread')

const LEG_SIGN = (n: number) => (n > 0 ? '+' : '−') + (Math.abs(n) > 1 ? Math.abs(n) : '')

function StructurePicker({ b }: { k: string; f?: FieldMeta; b: Binding }) {
  const { meta } = useEnv()
  const cur = String(b.values.structure)
  const pool = meta.structures.filter((s) => b.scope === 'overlay' || !s.portfolio_only)
  const pick = (name: string) => {
    if (name === cur) return
    const s = meta.structures.find((x) => x.name === name)
    const p: Record<string, unknown> = { structure: name }
    // covered structures hold to expiry so shares can be called away; fixed sizing would cap them at fixed_qty
    if (s?.portfolio_only) Object.assign(p, { exit_sessions_before_expiry: 0 }, b.values.sizing === 'fixed' ? { sizing: 'bp_pct' } : {})
    // a box's interest is a few points: commission-only costs when one is picked from another structure
    if (isBox(name) && !isBox(cur)) Object.assign(p, meta.box_costs ?? {}, { exit_sessions_before_expiry: 0 })
    b.patch(p)
  }
  const sel = meta.structures.find((s) => s.name === cur)
  const groups: { cat: 'sell' | 'buy'; title: string }[] = [
    { cat: 'sell', title: 'Sell premium (collect a credit)' },
    { cat: 'buy', title: 'Buy premium (pay a debit)' },
  ]
  return (
    <div className="grid gap-4">
      {groups.map((g) => (
        <div key={g.cat}>
          <p className="mb-1.5 text-xs font-bold uppercase tracking-wider text-muted" id={`${b.scope}-st-${g.cat}`}>
            {g.title}
          </p>
          <div role="radiogroup" aria-labelledby={`${b.scope}-st-${g.cat}`} className="grid grid-cols-2 gap-1.5 xl:grid-cols-3">
            {pool
              .filter((s) => s.category === g.cat)
              .map((s) => {
                const on = s.name === cur
                return (
                  <button
                    key={s.name}
                    type="button"
                    role="radio"
                    aria-checked={on}
                    onClick={() => pick(s.name)}
                    className={`flex min-h-12 items-center justify-between gap-2 rounded-lg border px-3 py-2 text-left ${
                      on ? 'border-accent bg-accent-soft' : 'border-rule bg-white hover:border-accent'
                    }`}
                  >
                    <span className="text-[15px] font-semibold leading-tight text-ink">
                      {s.name}
                      {s.portfolio_only && <span className="block text-xs font-normal text-muted">needs shares</span>}
                    </span>
                    <span className="num hidden shrink-0 text-xs text-muted sm:inline" aria-hidden>
                      {s.legs.map((l) => `${LEG_SIGN(l.side)}${l.kind}`).join(' ')}
                    </span>
                  </button>
                )
              })}
          </div>
        </div>
      ))}
      {sel && <p className="rounded-lg bg-soft px-3 py-2 text-sm text-muted">{sel.description}</p>}
      {isBox(cur) && String(b.values.ticker) !== 'SPX' && b.scope === 'options' && (
        <Note tone="warn">Box spreads are meant for SPX (European, cash-settled). On {String(b.values.ticker)} early assignment is not modeled.</Note>
      )}
    </div>
  )
}

function DteWindow({ b }: { k: string; f?: FieldMeta; b: Binding }) {
  const { meta } = useEnv()
  const fo = meta.fields.options
  const lo = fo.dte_min
  const hi = fo.dte_max
  return (
    <div>
      <Label hint="The expiry nearest the target DTE inside this window is used.">DTE window (days to expiry)</Label>
      <div className="grid max-w-[22rem] grid-cols-2 gap-3">
        <div>
          <label htmlFor={`${b.scope}-dte_min`} className="text-xs text-muted">
            At least
          </label>
          <NumInput id={`${b.scope}-dte_min`} f={lo} value={b.values.dte_min as number} onChange={(v) => b.set('dte_min', v)} />
        </div>
        <div>
          <label htmlFor={`${b.scope}-dte_max`} className="text-xs text-muted">
            At most
          </label>
          <NumInput id={`${b.scope}-dte_max`} f={hi} value={b.values.dte_max as number} onChange={(v) => b.set('dte_max', v)} />
        </div>
      </div>
    </div>
  )
}

/** A min/max pair (VIX, IV rank): each side blank = off. */
function RangeGuard({ k, f, b }: { k: string; f?: FieldMeta; b: Binding }) {
  const { meta } = useEnv()
  if (!f?.pair) return null
  const pf = meta.fields.options[f.pair]
  return (
    <div>
      <Label hint={`${f.hint ?? ''}. Leave a side blank to switch it off.`} help={f.help}>
        {f.label}
      </Label>
      <div className="grid max-w-[22rem] grid-cols-2 gap-3">
        <div>
          <label htmlFor={`${b.scope}-${k}`} className="text-xs text-muted">
            Min
          </label>
          <NumInput id={`${b.scope}-${k}`} f={f} value={b.values[k] as number | null} onChange={(v) => b.set(k, v)} onClear={() => b.set(k, null)} placeholder="off" />
        </div>
        <div>
          <label htmlFor={`${b.scope}-${f.pair}`} className="text-xs text-muted">
            Max
          </label>
          <NumInput id={`${b.scope}-${f.pair}`} f={pf} value={b.values[f.pair] as number | null} onChange={(v) => b.set(f.pair!, v)} onClear={() => b.set(f.pair!, null)} placeholder="off" />
        </div>
      </div>
    </div>
  )
}

function EventGuard({ k, f, b }: { k: string; f?: FieldMeta; b: Binding }) {
  const { meta } = useEnv()
  const kinds = meta.regime?.event_kinds ?? ['FOMC', 'CPI', 'NFP']
  const cur = (Array.isArray(b.values[k]) ? b.values[k] : []) as string[]
  const win = b.values.event_window
  const nf: FieldMeta = { label: 'Sessions', short: 'sessions', widget: 'number', min: 1, max: 252, step: 1, int: true, suffix: ' sessions' }
  return (
    <div>
      <Label hint={f?.hint} help={f?.help}>
        {f?.label ?? 'Avoid macro events'}
      </Label>
      <div className="flex flex-wrap gap-1.5" role="group" aria-label="Events to avoid">
        {kinds.map((e) => {
          const on = cur.includes(e)
          return (
            <label
              key={e}
              className={`inline-flex min-h-11 cursor-pointer items-center gap-2 rounded-lg border px-3 text-sm font-semibold ${on ? 'border-accent bg-accent-soft text-accent-ink' : 'border-rule text-ink'}`}
            >
              <input
                type="checkbox"
                checked={on}
                onChange={(ev) => b.set(k, ev.target.checked ? [...cur, e] : cur.filter((x) => x !== e))}
                className="h-4 w-4 accent-accent"
              />
              {e}
            </label>
          )
        })}
      </div>
      {cur.length > 0 && (
        <div className="mt-3">
          <p className="mb-1 text-xs text-muted">Skip the entry when a release falls</p>
          <Segmented
            name={`${b.scope}-event_window`}
            label="Event window"
            value={typeof win === 'number' ? 'n' : 'exp'}
            onChange={(v) => b.set('event_window', v === 'exp' ? 'before_expiry' : 3)}
            choices={[
              { value: 'exp', label: 'Before expiry' },
              { value: 'n', label: 'In the next N sessions' },
            ]}
          />
          {typeof win === 'number' && (
            <div className="mt-2 max-w-[12rem]">
              <NumInput id={`${b.scope}-event_window`} f={nf} value={win} onChange={(v) => b.set('event_window', v)} label="Event window in sessions" />
            </div>
          )}
        </div>
      )}
    </div>
  )
}

function OverlaySizeNote() {
  return (
    <p className="text-xs text-muted">
      In a portfolio the overlay sizes on the margin excess the shares leave (equity minus the stock’s initial requirement), in the
      same account.
    </p>
  )
}

function CoveredFixedWarning({ b }: { k: string; b: Binding }) {
  if (b.values.sizing !== 'fixed') return null
  return <Note tone="warn">Fixed sizing caps each covered entry at the fixed contract count.</Note>
}

function LeverageNote({ b }: { k: string; b: Binding }) {
  const lev = Number(b.values.leverage ?? 1)
  if (lev <= 1) return null
  return (
    <p className="text-xs text-muted">
      Above 1× the extra stock is bought with a margin loan that pays the T-bill rate plus the loan spread (Margin &amp; financing).
    </p>
  )
}

function PfCostsNote() {
  return <p className="text-xs text-muted">Option fees, commissions and slippage are set in the overlay’s Costs group.</p>
}

export const OPTION_OVERRIDES: Overrides = {
  structure: StructurePicker,
  dte_window: DteWindow,
  range_guard: RangeGuard,
  event_guard: EventGuard,
  '@overlay_size_note': OverlaySizeNote,
  '@covered_fixed_warning': CoveredFixedWarning,
}

export const PF_OVERRIDES: Overrides = {
  '@leverage_note': LeverageNote,
  '@pf_costs_note': PfCostsNote,
}

/** Start and end dates, bounded by the data, with quick ranges. */
export function DateRange({
  idPrefix,
  start,
  end,
  min,
  max,
  onChange,
  quick,
  children,
}: {
  idPrefix: string
  start: string
  end: string
  min: string
  max: string
  onChange: (start: string, end: string) => void
  quick: { label: string; start: string }[]
  children?: ReactNode
}) {
  const early = start < min
  const late = end > max
  return (
    <div>
      <div className="grid grid-cols-2 gap-3">
        <div>
          <label htmlFor={`${idPrefix}-start`} className="mb-1 block text-sm font-semibold text-ink">
            From
          </label>
          <input
            id={`${idPrefix}-start`}
            type="date"
            value={start}
            min={min}
            max={end || max}
            onChange={(e) => e.target.value && onChange(e.target.value, end)}
            className={`num block min-h-11 w-full rounded-lg border bg-white px-2 text-[15px] text-ink ${early ? 'border-warn' : 'border-rule'}`}
          />
        </div>
        <div>
          <label htmlFor={`${idPrefix}-end`} className="mb-1 block text-sm font-semibold text-ink">
            To
          </label>
          <input
            id={`${idPrefix}-end`}
            type="date"
            value={end}
            min={start || min}
            max={max}
            onChange={(e) => e.target.value && onChange(start, e.target.value)}
            className={`num block min-h-11 w-full rounded-lg border bg-white px-2 text-[15px] text-ink ${late ? 'border-warn' : 'border-rule'}`}
          />
        </div>
      </div>
      <div className="mt-2 flex flex-wrap gap-1.5" aria-label="Quick ranges">
        {quick.map((q) => (
          <button
            key={q.label}
            type="button"
            onClick={() => onChange(q.start < min ? min : q.start, max)}
            aria-pressed={start === (q.start < min ? min : q.start) && end === max}
            className={`min-h-11 rounded-lg border px-2.5 text-sm font-semibold ${
              start === (q.start < min ? min : q.start) && end === max ? 'border-accent bg-accent-soft text-accent-ink' : 'border-rule text-ink hover:border-accent'
            }`}
          >
            {q.label}
          </button>
        ))}
      </div>
      <p className="num mt-1 text-xs text-muted">
        Data: {longDate(min)} to {longDate(max)} (the last final session).
      </p>
      {early && <p className="mt-1 text-xs text-warn">Starts before the data ({monthYear(min)}): the first sessions have nothing to trade.</p>}
      {late && <p className="mt-1 text-xs text-warn">Ends after the last final session ({longDate(max)}).</p>}
      {children}
    </div>
  )
}
