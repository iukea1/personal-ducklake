import type { Config, ConfigKey, Meta } from '../types'

/**
 * Field metadata: a thin layer over /api/meta `fields` (source: backtest/optlab/fieldmeta.py). `installFieldMeta`
 * runs when the meta arrives (api.meta), before anything renders, and fills the exported tables below in place so
 * the existing imports (FIELDS, NULLABLE, KEY_LABEL, fieldLabel, ...) keep working.
 */

/** How a numeric field is shown and edited. `scale` multiplies the stored value for display (0.30 -> 30%). */
export interface FieldSpec {
  label: string
  short: string
  min: number
  max: number
  step: number
  scale?: number
  suffix?: string
  prefix?: string
  /** a short unit shown after the input, e.g. "×" or "bps" */
  unit?: string
  int?: boolean
  /** value used when a nullable field is switched on */
  onDefault?: number
  /** the input may go beyond the slider range */
  hardMin?: number
  hardMax?: number
}

export type Widget =
  | 'slider' | 'number' | 'select' | 'segmented' | 'toggle' | 'nullable' | 'text' | 'list' | 'custom' | 'part'

export interface Choice {
  value: string | null
  label: string
  /** shown under the control while this value is picked */
  help?: string
}

/** Visibility rule (optlab/fieldmeta.py docstring). An array = all of them. */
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

export interface FieldMeta extends Partial<Omit<FieldSpec, 'label' | 'short'>> {
  label: string
  short: string
  widget: Widget
  hint?: string
  help?: string
  choices?: Choice[]
  when?: Rule
  scope?: 'options'
  bare?: boolean
  width?: string
  full?: boolean
  size?: 'sm' | 'md'
  label_overlay?: string
  override?: string
  override_label?: string
  part_of?: string
  pair?: string
  range_from?: [string, string]
  /** builder overrides: the first variant whose rule holds replaces these keys (wing_width as a box spread's width) */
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
  /** false: not a builder step (fields edited elsewhere) */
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

/** Every options field's metadata, and the builder layout (empty until the meta arrives). */
export const META: FieldMetaPayload = { options: {}, portfolio: {}, groups: [], pf_groups: [], hidden: {}, pf_hidden: {} }

/** Numeric options fields (sliders, numbers, nullable numbers). */
export const FIELDS: Partial<Record<ConfigKey, FieldSpec>> = {}
/** Options fields that are null when off. */
export const NULLABLE: ConfigKey[] = []
/** Short label per options field (summaries, diffs). */
export const KEY_LABEL: Partial<Record<ConfigKey, string>> = {}

export const ENTRY_LABEL: Record<string, string> = {}
export const MARGIN_LABEL: Record<string, string> = {}
export const MARGIN_EXPLAIN: Record<string, string> = {}
export const SIZING_LABEL: Record<string, string> = {}

/** True for a field that carries a numeric spec. */
export function isNumeric(f: FieldMeta | undefined): f is FieldMeta & FieldSpec {
  return !!f && typeof f.min === 'number' && typeof f.max === 'number' && typeof f.step === 'number'
}

function choiceMap(f: FieldMeta | undefined, key: 'label' | 'help'): Record<string, string> {
  const out: Record<string, string> = {}
  for (const c of f?.choices ?? []) if (c.value !== null && c[key]) out[c.value] = c[key] as string
  return out
}

function refill<T extends object>(target: T, src: T) {
  for (const k of Object.keys(target)) delete (target as Record<string, unknown>)[k]
  Object.assign(target, src)
}

/** Fill the tables from /api/meta. Older servers without `fields` leave them empty. */
export function installFieldMeta(meta: Meta) {
  const p = meta.fields
  if (!p) return
  Object.assign(META, p)
  const fields: Partial<Record<ConfigKey, FieldSpec>> = {}
  const labels: Partial<Record<ConfigKey, string>> = {}
  NULLABLE.length = 0
  for (const [k, f] of Object.entries(p.options)) {
    labels[k as ConfigKey] = f.short
    if (isNumeric(f)) fields[k as ConfigKey] = f
    if (f.widget === 'nullable' || (f.widget === 'part' && f.onDefault !== undefined) || f.pair) NULLABLE.push(k as ConfigKey)
  }
  refill(FIELDS, fields)
  refill(KEY_LABEL, labels)
  refill(ENTRY_LABEL, choiceMap(p.options.entry_freq, 'label'))
  refill(MARGIN_LABEL, choiceMap(p.options.margin_model, 'label'))
  refill(MARGIN_EXPLAIN, choiceMap(p.options.margin_model, 'help'))
  refill(SIZING_LABEL, choiceMap(p.options.sizing, 'label'))
  pfInstallers.forEach((fn) => fn(p))
}

/** lib/portfolio.ts registers here (it imports this module, not the other way round). */
export const pfInstallers: ((p: FieldMetaPayload) => void)[] = []

export function fieldLabel(k: ConfigKey | string): string {
  return FIELDS[k as ConfigKey]?.short ?? KEY_LABEL[k as ConfigKey] ?? String(k).replace(/_/g, ' ')
}

/** Display a stored value in the field's display units, e.g. bp_pct 0.3 -> "30%". */
export function fmtField(k: ConfigKey | string, v: number | null | undefined): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return 'off'
  const f = FIELDS[k as ConfigKey]
  if (!f) return String(v)
  const d = v * (f.scale ?? 1)
  const digits = f.int ? 0 : decimals(f.step * (f.scale ?? 1))
  const s = Number(d.toFixed(digits)).toLocaleString('en-US', { maximumFractionDigits: digits })
  const suf = f.suffix ? (f.suffix.startsWith('%') ? '%' : '') : ''
  return `${f.prefix ?? ''}${s}${suf}`
}

export function decimals(step: number): number {
  const s = String(Number(step.toPrecision(6)))
  const i = s.indexOf('.')
  return i < 0 ? 0 : s.length - i - 1
}

/** JSON with object keys sorted, so two equal JSON-object settings (roll, pm_grid, after_loss) compare equal. */
function stableJson(v: unknown): string {
  return JSON.stringify(v, (_k, x) =>
    x && typeof x === 'object' && !Array.isArray(x)
      ? Object.fromEntries(Object.keys(x).sort().map((k) => [k, (x as Record<string, unknown>)[k]]))
      : x,
  )
}

/** Fields whose differences matter to a run (all of Config). Returns the keys that differ. */
export function diffConfig(a: Config, b: Config): ConfigKey[] {
  const keys = new Set([...Object.keys(a), ...Object.keys(b)]) as Set<ConfigKey>
  const out: ConfigKey[] = []
  for (const k of keys) {
    const x = a[k]
    const y = b[k]
    // a run saved before a field existed ran with its default
    if (x === undefined || y === undefined) continue
    if (Array.isArray(x) || Array.isArray(y)) {
      if (JSON.stringify(x ?? []) !== JSON.stringify(y ?? [])) out.push(k)
    } else if ((x && typeof x === 'object') || (y && typeof y === 'object')) {
      if (stableJson(x ?? null) !== stableJson(y ?? null)) out.push(k)    // JSON-object fields (JSON only)
    } else if (typeof x === 'number' && typeof y === 'number') {
      if (Math.abs(x - y) > 1e-9) out.push(k)
    } else if ((x ?? null) !== (y ?? null)) out.push(k)
  }
  return out
}
