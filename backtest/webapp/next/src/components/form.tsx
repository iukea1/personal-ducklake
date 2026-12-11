import { useEffect, useId, useState, type ComponentType, type ReactNode } from 'react'
import {
  changedKeys, evalRule, fieldVisible, fromDisplay, hardRange, toDisplay, withVariant,
  type Binding, type Choice, type FieldMeta, type GroupMeta, type SectionMeta,
} from '../lib/fields'

/**
 * Generic form controls for the advanced builder, in the Ledgerlight style: real labels, 44 px targets, tabular
 * numbers. `SchemaField` renders one engine field from its metadata; `GroupCard` one collapsible group of sections.
 */

const INPUT =
  'num block min-h-11 w-full rounded-lg border bg-white px-3 text-[15px] text-ink outline-none focus:border-accent disabled:bg-soft disabled:text-muted'

export function Label({ htmlFor, children, hint, help }: { htmlFor?: string; children: ReactNode; hint?: string; help?: string }) {
  const [open, setOpen] = useState(false)
  const hid = useId()
  return (
    <div className="mb-1">
      <div className="flex items-center gap-1">
        {htmlFor ? (
          <label htmlFor={htmlFor} className="text-sm font-semibold text-ink">
            {children}
          </label>
        ) : (
          <span className="text-sm font-semibold text-ink">{children}</span>
        )}
        {help && (
          <button
            type="button"
            onClick={() => setOpen(!open)}
            aria-expanded={open}
            aria-controls={hid}
            className="-my-2 inline-flex h-11 w-9 items-center justify-center rounded-lg text-muted hover:text-accent-ink"
          >
            <span className="inline-flex h-5 w-5 items-center justify-center rounded-full border border-current text-[11px] font-bold" aria-hidden>
              ?
            </span>
            <span className="sr-only">About {typeof children === 'string' ? children : 'this setting'}</span>
          </button>
        )}
      </div>
      {hint && <p className="text-xs text-muted">{hint}</p>}
      {help && open && (
        <p id={hid} className="mt-1 rounded-lg bg-soft px-3 py-2 text-xs leading-relaxed text-muted">
          {help}
        </p>
      )}
    </div>
  )
}

/** A number typed in display units (0.30 shown as 30 with a % suffix); commits every parseable keystroke. */
export function NumInput({
  id, f, value, onChange, disabled, label, onClear, placeholder,
}: {
  id: string
  f: FieldMeta
  value: number | null | undefined
  onChange: (v: number) => void
  disabled?: boolean
  label?: string
  /** an empty field means "off" (null) */
  onClear?: () => void
  placeholder?: string
}) {
  const shown = value === null || value === undefined || !Number.isFinite(value) ? '' : toDisplay(f, value)
  const [text, setText] = useState(shown)
  const [focus, setFocus] = useState(false)
  useEffect(() => {
    if (!focus) setText(shown)
  }, [shown, focus])
  const [lo, hi] = hardRange(f)
  const v = fromDisplay(f, text)
  const bad = text.trim() !== '' && (v === null || v < lo - 1e-12 || v > hi + 1e-12)
  const scale = f.scale ?? 1
  const right = f.suffix?.trim() || f.unit
  return (
    <div>
      <div className={`flex min-h-11 items-center rounded-lg border bg-white focus-within:border-accent ${bad ? 'border-loss' : 'border-rule'} ${disabled ? 'bg-soft' : ''}`}>
        {f.prefix && <span className="pl-3 text-[15px] text-muted" aria-hidden>{f.prefix}</span>}
        <input
          id={id}
          type="text"
          inputMode={f.int && lo >= 0 ? 'numeric' : 'decimal'}
          value={text}
          disabled={disabled}
          aria-label={label}
          aria-invalid={bad || undefined}
          onFocus={() => setFocus(true)}
          placeholder={placeholder}
          onBlur={() => {
            setFocus(false)
            if (v === null && !(onClear && text.trim() === '')) setText(shown)
          }}
          onChange={(e) => {
            setText(e.target.value)
            if (onClear && e.target.value.trim() === '') return onClear()
            const n = fromDisplay(f, e.target.value)
            if (n !== null) onChange(n)
          }}
          className={`num min-h-11 w-full min-w-0 flex-1 rounded-lg bg-transparent px-3 text-[15px] text-ink outline-none disabled:text-muted ${f.prefix ? 'pl-1' : ''}`}
        />
        {right && <span className="whitespace-nowrap pr-3 text-sm text-muted" aria-hidden>{right}</span>}
      </div>
      {bad && (
        <p className="mt-1 text-xs text-loss">
          Allowed: {Number.isFinite(lo) ? Number((lo * scale).toPrecision(6)) : '−∞'} to {Number.isFinite(hi) ? Number((hi * scale).toPrecision(6)) : '∞'}
          {f.suffix?.trim().startsWith('%') ? '%' : ''}. The server checks it too.
        </p>
      )}
    </div>
  )
}

export function Switch({ id, checked, onChange, label, hint }: { id: string; checked: boolean; onChange: (v: boolean) => void; label: ReactNode; hint?: string }) {
  return (
    <label htmlFor={id} className="flex min-h-11 cursor-pointer items-center justify-between gap-3">
      <span className="min-w-0">
        <span className="block text-sm font-semibold text-ink">{label}</span>
        {hint && <span className="block text-xs text-muted">{hint}</span>}
      </span>
      <span className="relative inline-flex shrink-0 items-center">
        <input id={id} type="checkbox" role="switch" checked={checked} onChange={(e) => onChange(e.target.checked)} className="peer sr-only" />
        <span className="h-7 w-12 rounded-full bg-rule transition-colors peer-checked:bg-accent peer-focus-visible:outline peer-focus-visible:outline-3 peer-focus-visible:outline-offset-2 peer-focus-visible:outline-accent" aria-hidden />
        <span className="absolute left-1 h-5 w-5 rounded-full bg-white shadow transition-transform peer-checked:translate-x-5" aria-hidden />
      </span>
    </label>
  )
}

export function Segmented({
  name, value, onChange, choices, label,
}: { name: string; value: string | null; onChange: (v: string | null) => void; choices: Choice[]; label: string }) {
  return (
    <div role="radiogroup" aria-label={label} className="flex flex-wrap gap-1.5">
      {choices.map((c) => {
        const on = (c.value ?? null) === (value ?? null)
        return (
          <button
            key={String(c.value)}
            type="button"
            role="radio"
            aria-checked={on}
            name={name}
            onClick={() => onChange(c.value)}
            className={`min-h-11 rounded-lg border px-3 text-sm font-semibold transition-colors ${
              on ? 'border-accent bg-accent-soft text-accent-ink' : 'border-rule bg-white text-ink hover:border-accent'
            }`}
          >
            {c.label}
          </button>
        )
      })}
    </div>
  )
}

/** UI-only blocks and bespoke widgets, by name (`@name` section items, `override` of a custom field). */
export type Overrides = Record<string, ComponentType<{ k: string; f?: FieldMeta; b: Binding }>>

export function SchemaField({ k, f: meta, b, overrides }: { k: string; f: FieldMeta; b: Binding; overrides: Overrides }) {
  const f = withVariant(meta, b)
  const id = `${b.scope}-${k}`
  const label = (b.scope === 'overlay' && f.label_overlay) || f.label
  const v = b.values[k]
  switch (f.widget) {
    case 'part':
      return null
    case 'custom': {
      const O = f.override ? overrides[f.override] : undefined
      return O ? <O k={k} f={f} b={b} /> : null
    }
    case 'slider': {
      const scale = f.scale ?? 1
      let lo = f.min ?? 0
      let hi = f.max ?? 100
      if (f.range_from) {
        const a = b.values[f.range_from[0]]
        const c = b.values[f.range_from[1]]
        if (typeof a === 'number') lo = a
        if (typeof c === 'number') hi = Math.max(c, lo + (f.step ?? 1))
      }
      const n = typeof v === 'number' ? v : lo
      return (
        <div>
          <Label htmlFor={id} hint={f.hint} help={f.help}>
            {label}
          </Label>
          <div className="grid grid-cols-[1fr_8.5rem] items-center gap-3">
            <input
              type="range"
              aria-label={`${label} slider`}
              min={lo * scale}
              max={hi * scale}
              step={(f.step ?? 1) * scale}
              value={Math.min(Math.max(n, lo), hi) * scale}
              onChange={(e) => b.set(k, fromDisplay(f, e.target.value) ?? n)}
              className="h-11 w-full accent-accent"
            />
            <NumInput id={id} f={f} value={v as number} onChange={(x) => b.set(k, x)} />
          </div>
        </div>
      )
    }
    case 'number':
      return (
        <div>
          <Label htmlFor={id} hint={f.hint} help={f.help}>
            {label}
          </Label>
          <div className="max-w-[16rem]">
            <NumInput id={id} f={f} value={v as number} onChange={(x) => b.set(k, x)} />
          </div>
        </div>
      )
    case 'nullable': {
      const on = v !== null && v !== undefined
      return (
        <div>
          <Switch
            id={`${id}-on`}
            checked={on}
            label={label}
            hint={f.hint}
            onChange={(x) => b.set(k, x ? (typeof b.defaults[k] === 'number' ? b.defaults[k] : (f.onDefault ?? f.min ?? 0)) : null)}
          />
          {on && (
            <div className="mt-1 max-w-[16rem]">
              <NumInput id={id} f={f} value={v as number} onChange={(x) => b.set(k, x)} label={label} />
            </div>
          )}
          {f.help && <HelpLine help={f.help} label={label} />}
        </div>
      )
    }
    case 'toggle':
      return (
        <div>
          <Switch id={id} checked={!!v} onChange={(x) => b.set(k, x)} label={label} hint={f.hint} />
          {f.help && <HelpLine help={f.help} label={label} />}
        </div>
      )
    case 'segmented':
    case 'select': {
      const choices = f.choices ?? []
      const cur = choices.find((c) => (c.value ?? null) === ((v as string | null) ?? null))
      return (
        <div>
          <Label htmlFor={f.widget === 'select' ? id : undefined} hint={f.hint} help={f.help}>
            {label}
          </Label>
          {f.widget === 'select' ? (
            <select
              id={id}
              value={(v as string | null) ?? '__null'}
              onChange={(e) => b.set(k, e.target.value === '__null' ? null : e.target.value)}
              className={`${INPUT} border-rule`}
            >
              {choices.map((c) => (
                <option key={String(c.value)} value={c.value ?? '__null'}>
                  {c.label}
                </option>
              ))}
            </select>
          ) : (
            <Segmented name={id} label={label} value={(v as string | null) ?? null} onChange={(x) => b.set(k, x)} choices={choices} />
          )}
          {cur?.help && <p className="mt-1.5 text-xs leading-relaxed text-muted">{cur.help}</p>}
        </div>
      )
    }
    case 'text':
    case 'list': {
      const text = f.widget === 'list' && Array.isArray(v) ? v.join(', ') : String(v ?? '')
      return (
        <div>
          <Label htmlFor={id} hint={f.hint} help={f.help}>
            {label}
          </Label>
          <input
            id={id}
            key={text}
            defaultValue={text}
            onBlur={(e) => {
              const t = e.target.value
              b.set(k, f.widget === 'list' ? t.split(',').map((x) => x.trim()).filter(Boolean) : t.trim())
            }}
            className={`${INPUT} max-w-[16rem] border-rule`}
          />
        </div>
      )
    }
  }
  return null
}

function HelpLine({ help, label }: { help: string; label: string }) {
  const [open, setOpen] = useState(false)
  const id = useId()
  return (
    <div>
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        aria-controls={id}
        className="-ml-1 inline-flex min-h-11 items-center px-1 text-xs font-semibold text-accent-ink underline underline-offset-2"
      >
        {open ? 'Hide details' : 'Details'}
        <span className="sr-only"> about {label}</span>
      </button>
      {open && (
        <p id={id} className="rounded-lg bg-soft px-3 py-2 text-xs leading-relaxed text-muted">
          {help}
        </p>
      )}
    </div>
  )
}

function itemVisible(it: string, fields: Record<string, FieldMeta>, b: Binding, overrides: Overrides, skip: Set<string>): boolean {
  if (skip.has(it)) return false
  if (it.startsWith('@')) return !!overrides[it]
  const f = fields[it]
  if (f?.widget === 'custom' && !(f.override && overrides[f.override])) return false
  return fieldVisible(f, b)
}

export function SchemaSection({ s, fields, b, overrides, skip }: {
  s: SectionMeta
  fields: Record<string, FieldMeta>
  b: Binding
  overrides: Overrides
  skip: Set<string>
}) {
  if (!evalRule(s.when, b)) return null
  const items = s.items.filter((it) => itemVisible(it, fields, b, overrides, skip))
  if (!items.length) return null
  return (
    <fieldset className="grid gap-4" data-section={s.id}>
      {s.title && <legend className="mb-1 text-xs font-bold uppercase tracking-wider text-muted">{s.title}</legend>}
      {s.note && <p className="-mt-2 text-xs text-muted">{s.note}</p>}
      {items.map((it) => {
        if (it.startsWith('@')) {
          const O = overrides[it]
          return <O key={it} k={it} b={b} />
        }
        return <SchemaField key={it} k={it} f={fields[it]} b={b} overrides={overrides} />
      })}
    </fieldset>
  )
}

/** Sections of a group that have something to show. */
export function visibleSections(g: GroupMeta, fields: Record<string, FieldMeta>, b: Binding, overrides: Overrides, skip: Set<string>) {
  return g.sections.filter((s) => evalRule(s.when, b) && s.items.some((it) => itemVisible(it, fields, b, overrides, skip)))
}

/** One collapsible group: its sections, then an "advanced" fold. `problems` are the server messages it owns. */
export function GroupCard({
  g, fields, b, overrides, skip, open, onToggle, problems, summary,
}: {
  g: GroupMeta
  fields: Record<string, FieldMeta>
  b: Binding
  overrides: Overrides
  skip: Set<string>
  open: boolean
  onToggle: () => void
  problems: string[]
  summary?: string
}) {
  const secs = visibleSections(g, fields, b, overrides, skip)
  const changed = changedKeys(g, fields, b, skip).length
  const adv = secs.filter((s) => s.advanced)
  const advChanged = adv.some((s) => s.items.some((k) => k in b.defaults && JSON.stringify(b.values[k]) !== JSON.stringify(b.defaults[k])))
  const [showAdv, setShowAdv] = useState(advChanged)
  if (!secs.length) return null
  const hid = `${b.scope}-grp-${g.id}`
  return (
    <section className={`rounded-xl border bg-white ${problems.length ? 'border-loss/50' : 'border-rule'}`} aria-labelledby={`${hid}-h`}>
      <h3 id={`${hid}-h`} className="m-0">
        <button
          type="button"
          onClick={onToggle}
          aria-expanded={open}
          aria-controls={hid}
          className="flex min-h-14 w-full items-center gap-3 rounded-xl px-4 text-left hover:bg-soft sm:px-5"
        >
          <span className="min-w-0 flex-1">
            <span className="block text-[16px] font-semibold text-ink">{g.title}</span>
            {summary && !open && <span className="block truncate text-xs text-muted">{summary}</span>}
          </span>
          {problems.length > 0 && (
            <span className="rounded-full bg-loss-soft px-2 py-0.5 text-xs font-semibold text-loss">
              {problems.length} to fix
            </span>
          )}
          {changed > 0 && (
            <span className="rounded-full bg-accent-soft px-2 py-0.5 text-xs font-semibold text-accent-ink">{changed} changed</span>
          )}
          <svg width="18" height="18" viewBox="0 0 20 20" aria-hidden className={`shrink-0 text-muted transition-transform ${open ? 'rotate-180' : ''}`}>
            <path d="M5 7.5 10 12.5 15 7.5" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
        </button>
      </h3>
      {open && (
        <div id={hid} className="grid gap-6 border-t border-rule px-4 pb-5 pt-4 sm:px-5">
          {problems.map((p) => (
            <p key={p} role="alert" className="rounded-lg border border-loss/30 bg-loss-soft px-3 py-2 text-sm text-loss">
              {p}
            </p>
          ))}
          {secs
            .filter((s) => !s.advanced)
            .map((s) => (
              <SchemaSection key={s.id} s={s} fields={fields} b={b} overrides={overrides} skip={skip} />
            ))}
          {adv.length > 0 && (
            <div className="rounded-lg border border-rule">
              <button
                type="button"
                onClick={() => setShowAdv(!showAdv)}
                aria-expanded={showAdv}
                className="flex min-h-11 w-full items-center justify-between gap-2 rounded-lg px-3 text-left text-sm font-semibold text-ink hover:bg-soft"
              >
                <span>
                  More: <span className="font-normal text-muted">{adv.map((s) => s.title).join(', ')}</span>
                </span>
                <span className="text-muted">{showAdv ? 'Hide' : 'Show'}</span>
              </button>
              {showAdv && (
                <div className="grid gap-6 border-t border-rule px-3 pb-4 pt-3">
                  {adv.map((s) => (
                    <SchemaSection key={s.id} s={s} fields={fields} b={b} overrides={overrides} skip={skip} />
                  ))}
                </div>
              )}
            </div>
          )}
        </div>
      )}
    </section>
  )
}
