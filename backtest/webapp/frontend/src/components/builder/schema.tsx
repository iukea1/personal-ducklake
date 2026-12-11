import { useState, type ComponentType, type ReactNode } from 'react'
import type { Choice, FieldMeta, FieldSpec, GroupMeta, Rule, SectionMeta } from '../../lib/fields'
import type { Structure } from '../../types'
import { cx, FieldLabel, Icon, NumberInput, OptionalField, Segmented, Select, SliderField, ToggleRow } from '../ui'

/**
 * Generated builder forms: one renderer per widget kind (SchemaField), a section and a group (one builder step)
 * laid out from the field metadata (optlab/fieldmeta.py via /api/meta). Bespoke UI plugs in as named overrides:
 * a field with widget 'custom' names one in `override`, and a section item '@name' is a UI-only block.
 */

/** What a generated form edits: the options config, the overlay config or the portfolio config. */
export interface Binding {
  values: Record<string, unknown>
  defaults: Record<string, unknown>
  set: (k: string, v: unknown) => void
  patch: (p: Record<string, unknown>) => void
  /** nullable fields: on (remembered value or onDefault) / off (null) */
  toggle: (k: string, on: boolean) => void
  scope: 'options' | 'overlay' | 'portfolio'
  structure?: Structure
}

export interface OverrideProps {
  k: string
  f?: FieldMeta
  b: Binding
}
export type Overrides = Record<string, ComponentType<OverrideProps>>

const NULL = '__null'

export function evalRule(r: Rule | undefined, b: Binding): boolean {
  if (!r) return true
  if (Array.isArray(r)) return r.every((x) => evalRule(x, b))
  if ('all' in r) return r.all.every((x) => evalRule(x, b))
  if ('any' in r) return r.any.some((x) => evalRule(x, b))
  if ('not' in r) return !evalRule(r.not, b)
  if ('scope' in r) return b.scope === r.scope
  if ('covered' in r) return !!b.structure?.portfolio_only === r.covered
  if ('structure' in r) return r.structure.includes(String(b.values.structure))
  if ('legs' in r) {
    const legs = b.structure?.legs ?? []
    switch (r.legs) {
      case 'main_put':
        return legs.some((l) => l.role === 'main' && l.kind === 'P')
      case 'main_call':
        return legs.some((l) => l.role === 'main' && l.kind === 'C')
      case 'wing':
        return legs.some((l) => l.role === 'wing')
      case 'short':
        return legs.some((l) => l.side < 0)
    }
  }
  if ('field' in r) {
    const v = b.values[r.field] ?? null
    if ('set' in r && r.set !== undefined) return (v !== null) === r.set
    if ('eq' in r) return v === r.eq
    if ('ne' in r) return v !== r.ne
    if ('in' in r && r.in) return r.in.includes(v)
  }
  return true
}

/** The field's metadata with its first matching variant merged in (optlab/fieldmeta.py `variants`). */
export function withVariant(f: FieldMeta, b: Binding): FieldMeta {
  const v = f.variants?.find((x) => evalRule(x.when, b))
  if (!v) return f
  const { when: _when, ...keys } = v
  return { ...f, ...keys }
}

/** The field renders in this binding (its own rule and scope; 'part' fields render inside their owner). */
export function fieldVisible(f: FieldMeta | undefined, b: Binding): boolean {
  if (!f || f.widget === 'part') return false
  if (f.scope === 'options' && b.scope === 'overlay') return false
  return evalRule(f.when, b)
}

export function same(a: unknown, b: unknown): boolean {
  if (typeof a === 'number' && typeof b === 'number') return Math.abs(a - b) <= 1e-9
  if (a && b && typeof a === 'object') return JSON.stringify(a) === JSON.stringify(b)
  return (a ?? null) === (b ?? null)
}

const IGNORE_DIRTY = new Set(['ticker', 'start', 'end', 'capital', 'holdings', 'benchmark'])

/** Keys of a group's fields (incl. 'part' fields) that differ from the defaults. */
export function changedKeys(g: GroupMeta, fields: Record<string, FieldMeta>, b: Binding, advancedOnly = false): string[] {
  const out: string[] = []
  for (const s of g.sections) {
    if (advancedOnly && !s.advanced) continue
    for (const k of s.items) {
      const f = fields[k]
      if (!f || IGNORE_DIRTY.has(k) || (f.scope === 'options' && b.scope === 'overlay')) continue
      if (k in b.defaults && !same(b.values[k], b.defaults[k])) out.push(k)
    }
  }
  return out
}

function choiceValue(v: unknown): string {
  return v === null || v === undefined ? NULL : String(v)
}

function ChoiceHelp({ f, v }: { f: FieldMeta; v: unknown }) {
  const help = f.choices?.find((c) => c.value === (v ?? null))?.help
  return help ? <p className="-mt-1 text-xs leading-relaxed text-faint">{help}</p> : null
}

function options(f: FieldMeta): { value: string; label: string }[] {
  return (f.choices ?? []).map((c: Choice) => ({ value: c.value ?? NULL, label: c.label }))
}

/** One field from its metadata. */
export function SchemaField({ k, f: meta, b, overrides, sectionTitle }: {
  k: string
  f: FieldMeta
  b: Binding
  overrides: Overrides
  /** a full-width control whose label repeats its section title shows only the hint */
  sectionTitle?: string
}) {
  const f = withVariant(meta, b)
  const label = (b.scope === 'overlay' && f.label_overlay) || f.label
  const repeats = !!sectionTitle && sectionTitle.toLowerCase() === label.toLowerCase()
  const v = b.values[k]
  const info = f.help
  switch (f.widget) {
    case 'part':
      return null
    case 'custom': {
      const O = f.override ? overrides[f.override] : undefined
      return O ? <O k={k} f={f} b={b} /> : null
    }
    case 'slider': {
      const [lo, hi] = f.range_from ?? []
      const min = lo ? (b.values[lo] as number) : undefined
      const max = hi ? Math.max(b.values[hi] as number, (min ?? 0) + 1) : undefined
      return (
        <SliderField label={label} hint={f.hint} info={info} value={v as number} onChange={(x) => b.set(k, x)}
          spec={f as FieldSpec} min={min} max={max} />
      )
    }
    case 'number':
      return (
        <div className="flex items-center justify-between gap-3">
          <div className="min-w-0" title={info}>
            <div className="text-sm text-fg">{label}</div>
            {f.hint && <div className="text-xs text-faint">{f.hint}</div>}
          </div>
          <NumberInput value={v as number} onChange={(x) => b.set(k, x)} spec={f as FieldSpec} ariaLabel={label}
            width={f.width ?? 'w-24'} />
        </div>
      )
    case 'nullable':
      return (
        <OptionalField label={label} hint={f.hint} info={info} value={(v ?? null) as number | null}
          onToggle={(on) => b.toggle(k, on)} onChange={(x) => b.set(k, x)} spec={f as FieldSpec} bare={f.bare} />
      )
    case 'toggle':
      return <ToggleRow label={label} hint={f.hint} info={info} checked={!!v} onChange={(x) => b.set(k, x)} />
    case 'segmented':
    case 'select': {
      const onChange = (x: string) => b.set(k, x === NULL ? null : x)
      const control =
        f.widget === 'select' ? (
          <Select label={label} value={choiceValue(v)} onChange={onChange} options={options(f)} />
        ) : (
          <Segmented label={label} size={f.size ?? (f.full ? 'md' : 'sm')} value={choiceValue(v)} onChange={onChange}
            options={options(f)} />
        )
      if (f.full || f.widget === 'select') {
        return (
          <div className="flex flex-col gap-2.5">
            <div>
              {repeats ? (
                f.hint && <div className="mb-1.5 text-xs text-faint" title={info}>{f.hint}</div>
              ) : (
                <FieldLabel hint={f.hint} info={info}>{label}</FieldLabel>
              )}
              {control}
            </div>
            <ChoiceHelp f={f} v={v} />
          </div>
        )
      }
      return (
        <div className="flex flex-col gap-2.5">
          <div className="flex items-center justify-between gap-3">
            <div className="min-w-0" title={info}>
              <div className="text-sm text-fg">{label}</div>
              {f.hint && <div className="text-xs text-faint">{f.hint}</div>}
            </div>
            <div className="w-48 shrink-0">{control}</div>
          </div>
          <ChoiceHelp f={f} v={v} />
        </div>
      )
    }
    case 'text':
    case 'list': {
      const text = f.widget === 'list' && Array.isArray(v) ? v.join(', ') : String(v ?? '')
      return (
        <label className="block" title={info}>
          <span className="mb-1 block text-sm text-fg">{label}</span>
          <input
            defaultValue={text}
            key={text}
            onBlur={(e) => {
              const t = e.target.value
              b.set(k, f.widget === 'list' ? t.split(',').map((x) => x.trim()).filter(Boolean) : t)
            }}
            className="h-10 w-full rounded-md border border-line bg-panel-2 px-2 text-sm text-fg outline-none focus:border-accent sm:h-9"
          />
          {f.hint && <span className="mt-1 block text-xs text-faint">{f.hint}</span>}
        </label>
      )
    }
  }
}

function itemVisible(it: string, fields: Record<string, FieldMeta>, b: Binding, overrides: Overrides): boolean {
  if (it.startsWith('@')) return !!overrides[it]
  return fieldVisible(fields[it], b)
}

export function SectionTitle({ children, right }: { children: ReactNode; right?: ReactNode }) {
  return (
    <div className="flex min-h-5 items-center justify-between gap-2">
      <div className="text-[11px] font-semibold tracking-wider text-faint uppercase">{children}</div>
      {right}
    </div>
  )
}

export function SchemaSection({ s, fields, b, overrides }: {
  s: SectionMeta
  fields: Record<string, FieldMeta>
  b: Binding
  overrides: Overrides
}) {
  if (!evalRule(s.when, b)) return null
  const items = s.items.filter((it) => itemVisible(it, fields, b, overrides))
  if (!items.length) return null
  return (
    <section className="flex flex-col gap-3" data-section={s.id}>
      {s.title && <SectionTitle>{s.title}</SectionTitle>}
      {s.note && <p className="-mt-1 text-xs leading-relaxed text-faint">{s.note}</p>}
      {items.map((it) => {
        if (it.startsWith('@')) {
          const O = overrides[it]
          return <O key={it} k={it} b={b} />
        }
        return <SchemaField key={it} k={it} f={fields[it]} b={b} overrides={overrides} sectionTitle={s.title} />
      })}
    </section>
  )
}

/** One builder step: its common sections, then an "Advanced" fold with the advanced ones. */
export function SchemaGroup({ g, fields, b, overrides }: {
  g: GroupMeta
  fields: Record<string, FieldMeta>
  b: Binding
  overrides: Overrides
}) {
  const adv = g.sections.filter((s) => s.advanced && evalRule(s.when, b))
  const advChanged = changedKeys(g, fields, b, true).length
  const [open, setOpen] = useState(advChanged > 0)
  return (
    <div className="flex flex-col gap-6">
      {g.sections
        .filter((s) => !s.advanced)
        .map((s) => (
          <SchemaSection key={s.id} s={s} fields={fields} b={b} overrides={overrides} />
        ))}
      {adv.length > 0 && (
        <div className="rounded-lg border border-line">
          <button
            type="button"
            onClick={() => setOpen(!open)}
            aria-expanded={open}
            className="flex min-h-10 w-full items-center justify-between gap-2 rounded-lg px-3 text-left hover:bg-panel-2"
          >
            <span className="text-[11px] font-semibold tracking-wider text-faint uppercase">
              Advanced
              <span className="ml-2 font-normal tracking-normal normal-case">
                {adv.map((s) => s.title).join(' · ')}
              </span>
            </span>
            <span className="flex items-center gap-2">
              {advChanged > 0 && (
                <span className="rounded-full bg-accent-soft px-1.5 text-[10.5px] font-medium text-accent">
                  {advChanged} set
                </span>
              )}
              <Icon name="chev" className={cx('size-4 text-faint transition-transform', open && 'rotate-180')} />
            </span>
          </button>
          {open && (
            <div className="fade-in flex flex-col gap-6 border-t border-line px-3 pt-3 pb-4">
              {adv.map((s) => (
                <SchemaSection key={s.id} s={s} fields={fields} b={b} overrides={overrides} />
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  )
}
