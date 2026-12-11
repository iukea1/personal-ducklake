/**
 * Field metadata from /api/meta `fields` (source: backtest/optlab/fieldmeta.py): what each engine setting is called,
 * how it is edited and when it applies. The advanced builder renders every field from this, so a new engine field
 * appears without a UI change. Rules and variants follow the classic app (webapp/frontend/src/lib/fields.ts and
 * components/builder/schema.tsx).
 */
import type { StructureMeta } from './types'

export type Widget = 'slider' | 'number' | 'select' | 'segmented' | 'toggle' | 'nullable' | 'text' | 'list' | 'custom' | 'part'

export interface Choice {
  value: string | null
  label: string
  help?: string
}

export type Rule =
  | Rule[]
  | { field: string; eq?: unknown; ne?: unknown; in?: unknown[]; set?: boolean }
  | { legs: 'main_put' | 'main_call' | 'wing' | 'short' }
  | { structure: string[] }
  | { covered: boolean }
  | { scope: 'options' | 'overlay' }
  | { all: Rule[] }
  | { any: Rule[] }
  | { not: Rule }

export interface FieldMeta {
  label: string
  short: string
  widget: Widget
  hint?: string
  help?: string
  choices?: Choice[]
  when?: Rule
  scope?: 'options'
  min?: number
  max?: number
  step?: number
  scale?: number
  suffix?: string
  prefix?: string
  unit?: string
  int?: boolean
  onDefault?: number
  hardMin?: number
  hardMax?: number
  label_overlay?: string
  override?: string
  part_of?: string
  pair?: string
  range_from?: [string, string]
  variants?: (Partial<Omit<FieldMeta, 'variants'>> & { when: Rule })[]
  group?: string
  section?: string
}

export interface SectionMeta {
  id: string
  title: string
  items: string[]
  when?: Rule
  advanced?: boolean
  note?: string
}

export interface GroupMeta {
  id: string
  title: string
  short: string
  sections: SectionMeta[]
  builder?: boolean
}

export interface FieldMetaPayload {
  options: Record<string, FieldMeta>
  portfolio: Record<string, FieldMeta>
  groups: GroupMeta[]
  pf_groups: GroupMeta[]
  hidden: Record<string, string>
  pf_hidden: Record<string, string>
}

/** What a rendered form edits: the options config, the overlay config or the portfolio config. */
export interface Binding {
  values: Record<string, unknown>
  defaults: Record<string, unknown>
  set: (k: string, v: unknown) => void
  patch: (p: Record<string, unknown>) => void
  scope: 'options' | 'overlay' | 'portfolio'
  structure?: StructureMeta
}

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

/** The field's metadata with its first matching variant merged in (wing_width as a box spread's width). */
export function withVariant(f: FieldMeta, b: Binding): FieldMeta {
  const v = f.variants?.find((x) => evalRule(x.when, b))
  if (!v) return f
  const keys: Partial<FieldMeta> & { when?: Rule } = { ...v }
  delete keys.when
  return { ...f, ...keys }
}

/** The field renders in this binding: its own rule and scope; 'part' fields render inside their owner. */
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

/** Field keys a group holds, including the 'part' fields edited inside their owner. */
export function groupKeys(g: GroupMeta, fields: Record<string, FieldMeta>): string[] {
  const out: string[] = []
  for (const s of g.sections)
    for (const k of s.items) {
      if (k.startsWith('@')) continue
      out.push(k)
      for (const [pk, pf] of Object.entries(fields)) if (pf.part_of === k) out.push(pk)
    }
  return [...new Set(out)]
}

/** Keys of a group that differ from the defaults (visible ones only). */
export function changedKeys(g: GroupMeta, fields: Record<string, FieldMeta>, b: Binding, skip: Set<string>): string[] {
  return groupKeys(g, fields).filter((k) => {
    if (skip.has(k)) return false
    const f = fields[k]
    if (!f) return false
    const owner = f.part_of ? fields[f.part_of] : f
    if (!owner || (owner.scope === 'options' && b.scope === 'overlay') || !evalRule(owner.when, b)) return false
    return k in b.defaults && !same(b.values[k], b.defaults[k])
  })
}

export function decimals(step: number): number {
  const s = String(Number(step.toPrecision(6)))
  const i = s.indexOf('.')
  return i < 0 ? 0 : s.length - i - 1
}

/** A stored value in display units: bp_pct 0.3 -> "30". */
export function toDisplay(f: FieldMeta, v: number): string {
  const scale = f.scale ?? 1
  const digits = f.int ? 0 : Math.max(decimals((f.step ?? 1) * scale), 0)
  return String(Number((v * scale).toFixed(Math.min(digits + 2, 8))))
}

/** Display units back to the stored value, clamped to the hard range; null when not a number. */
export function fromDisplay(f: FieldMeta, text: string): number | null {
  const t = text.trim().replace(/,/g, '')
  if (t === '' || t === '-' || t === '.') return null
  const n = Number(t)
  if (!Number.isFinite(n)) return null
  const scale = f.scale ?? 1
  let v = n / scale
  if (f.int) v = Math.round(v)
  return Number(v.toPrecision(12))
}

/** The range a field's value must stay inside, in stored units. */
export function hardRange(f: FieldMeta): [number, number] {
  const lo = f.hardMin ?? f.min ?? -Infinity
  const hi = f.hardMax ?? f.max ?? Infinity
  return [lo, hi]
}

/** A value for display in a summary: 0.3 with scale 100 -> "30%". */
export function fmtValue(f: FieldMeta | undefined, v: unknown): string {
  if (v === null || v === undefined) return 'off'
  if (typeof v === 'boolean') return v ? 'on' : 'off'
  if (Array.isArray(v)) return v.length ? v.join(', ') : 'none'
  if (typeof v === 'number' && f) {
    const s = toDisplay(f, v)
    const suf = f.suffix ? (f.suffix.trim().startsWith('%') ? '%' : '') : ''
    return `${f.prefix ?? ''}${s}${suf}${f.unit && !suf ? ` ${f.unit}` : ''}`
  }
  const c = f?.choices?.find((x) => x.value === v)
  return c ? c.label : String(v)
}
