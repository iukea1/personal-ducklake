import { useState } from 'react'
import { useStore } from '../../store'
import { decimals, diffConfig, type FieldSpec } from '../../lib/fields'
import { addYears, num } from '../../lib/format'
import type { Config, ConfigKey, EventKind, Structure } from '../../types'
import { PayoffIcon, withRatio } from '../PayoffIcon'
import { Chip, cx, DualRange, Icon, NumberInput, Segmented, Toggle } from '../ui'
import { useCfg } from './cfg'
import type { OverrideProps, Overrides } from './schema'

/**
 * The bespoke parts of the options builder, by name. A field with widget 'custom' in optlab/fieldmeta.py names one
 * of these in `override`; a section item '@name' is a UI-only block. Everything else renders from the metadata.
 */

export function useStructure(): Structure | undefined {
  const meta = useStore((s) => s.meta)
  const name = useCfg().c?.structure
  return meta?.structures.find((s) => s.name === name)
}

export function DateInput({
  label,
  value,
  min,
  max,
  onChange,
}: {
  label: string
  value: string
  min?: string
  max?: string
  onChange: (v: string) => void
}) {
  return (
    <label className="block">
      <span className="mb-1 block text-xs text-faint">{label}</span>
      <input
        type="date"
        value={value}
        min={min}
        max={max}
        onChange={(e) => e.target.value && onChange(e.target.value)}
        className="h-10 w-full min-w-0 rounded-md border border-line bg-panel-2 px-2 text-sm text-fg outline-none focus:border-accent sm:h-9"
      />
    </label>
  )
}

export function maxDate(a: string, b: string) {
  return a > b ? a : b
}

function firstSentence(s: string) {
  const i = s.indexOf('. ')
  return i > 0 ? s.slice(0, i + 1) : s
}

/* ----------------------------------------------------------------------------------------- structure + presets */

const isBox = (name: string) => name.endsWith('box spread')

function StructurePicker() {
  const meta = useStore((s) => s.meta)!
  const { c, set, patch, presetName, applyPreset, scope } = useCfg()
  const current = useStructure()
  const [cat, setCat] = useState<'sell' | 'buy'>(current?.category ?? 'sell')
  // a covered call needs shares to cover it: portfolio overlay only
  const pool = meta.structures.filter((s) => s.category === cat && (scope === 'overlay' || !s.portfolio_only))
  const preset = meta.presets.find((p) => p.name === presetName)
  const changed = preset
    ? diffConfig({ ...preset.config, ticker: c.ticker, start: c.start, end: c.end, capital: c.capital }, c)
    : []

  return (
    <div className="flex flex-col gap-4">
      <div>
        <div className="mb-2 flex items-center justify-between gap-2">
          <div className="text-[11px] font-semibold tracking-wider text-faint uppercase">Quick start</div>
          {preset && changed.length > 0 && (
            <button
              type="button"
              onClick={() => applyPreset(preset.name)}
              className="inline-flex min-h-8 items-center gap-1 rounded-md px-1.5 text-xs text-accent hover:bg-accent-soft"
              title={`Reset to “${preset.name}”`}
            >
              <Icon name="reset" className="size-3.5" />
              Reset to preset
            </button>
          )}
        </div>
        <div className="-mx-1 flex snap-x gap-2 overflow-x-auto px-1 pb-1 no-scrollbar">
          {meta.presets.map((p) => (
            <Chip
              key={p.name}
              active={p.name === presetName && changed.length === 0}
              onClick={() => {
                applyPreset(p.name)
                const s = meta.structures.find((x) => x.name === p.config.structure)
                if (s) setCat(s.category)
              }}
              className="snap-start"
            >
              <span title={p.description}>{p.name}</span>
            </Chip>
          ))}
        </div>
      </div>

      <Segmented
        label="Premium"
        value={cat}
        onChange={(v) => {
          setCat(v)
          const first = meta.structures.find((s) => s.category === v)
          if (current?.category !== v && first) set('structure', first.name)
        }}
        options={[
          { value: 'sell', label: 'Sell premium' },
          { value: 'buy', label: 'Buy premium' },
        ]}
      />

      <div className="grid grid-cols-1 gap-2 min-[360px]:grid-cols-2 @xl:grid-cols-3" role="radiogroup" aria-label="Structure">
        {pool.map((s) => {
          const active = s.name === c.structure
          return (
            <button
              key={s.name}
              type="button"
              role="radio"
              aria-checked={active}
              onClick={() =>
                // a covered call hides the sizing control, and fixed sizing would silently cap it at fixed_qty;
                // it holds to expiry by default so shares can be called away
                s.portfolio_only && s.name !== c.structure
                  ? patch({
                      structure: s.name,
                      exit_sessions_before_expiry: 0,
                      ...(c.sizing === 'fixed' ? { sizing: 'bp_pct' as const } : {}),
                    })
                  : // a box's interest is a few points: commission-only costs (meta.box_costs) when one is picked
                    // from another structure; edits to the costs afterwards stay
                    isBox(s.name) && !isBox(c.structure)
                    ? patch({ structure: s.name, ...(meta.box_costs ?? {}) })
                    : set('structure', s.name)
              }
              className={cx(
                'flex min-h-16 items-start gap-2.5 rounded-lg border p-2.5 text-left transition-colors duration-150',
                active ? 'border-accent bg-accent-soft' : 'border-line bg-panel-2 hover:border-line-strong',
              )}
            >
              <PayoffIcon
                legs={s.name.endsWith('ratio spread') ? withRatio(s.legs, c.ratio_shorts) : s.legs}
                box={s.name.endsWith('box spread')}
                active={active}
                className="mt-0.5 h-[26px] w-[44px] shrink-0"
              />
              <span className="min-w-0">
                <span className="block text-[13px] leading-tight font-medium text-fg">{s.name}</span>
                <span className="mt-0.5 line-clamp-2 block text-[11.5px] leading-snug text-muted">
                  {firstSentence(s.description)}
                </span>
              </span>
            </button>
          )
        })}
      </div>
      {current && <p className="text-xs leading-relaxed text-muted">{current.description}</p>}
    </div>
  )
}

/* ----------------------------------------------------------------------------------------- expiry window, range */

function DteWindow() {
  const { c, patch } = useCfg()
  return (
    <div>
      <div className="flex items-center justify-between">
        <span className="text-sm text-fg">DTE window</span>
        <span className="text-sm tabular-nums text-muted">
          {c.dte_min}–{c.dte_max} days
        </span>
      </div>
      <DualRange
        label="DTE window"
        lo={c.dte_min}
        hi={c.dte_max}
        min={0}
        max={Math.max(180, c.dte_max)}
        onChange={(a, b) => patch({ dte_min: a, dte_max: b, target_dte: Math.min(Math.max(c.target_dte, a), b) })}
      />
    </div>
  )
}

function DateRange() {
  const meta = useStore((s) => s.meta)!
  const ticker = useStore((s) => s.ticker)
  const { c, set, patch } = useCfg()
  const lo = ticker?.options_start ?? meta.options_start
  const hi = ticker?.last_date ?? c.end
  const range = (years: number | null) => {
    const start = years === null ? lo : maxDate(lo, addYears(hi, -years))
    patch({ start, end: hi })
  }
  const isRange = (years: number | null) =>
    c.end === hi && c.start === (years === null ? lo : maxDate(lo, addYears(hi, -years)))
  return (
    <>
      <div className="flex gap-2">
        {([['1Y', 1], ['2Y', 2], ['Max', null]] as const).map(([l, y]) => (
          <Chip key={l} active={isRange(y)} onClick={() => range(y)}>
            {l}
          </Chip>
        ))}
      </div>
      <div className="grid grid-cols-2 gap-2">
        <DateInput label="From" value={c.start} min={lo} max={c.end} onChange={(v) => set('start', v)} />
        <DateInput label="To" value={c.end} min={c.start} max={hi} onChange={(v) => set('end', v)} />
      </div>
    </>
  )
}

/* ----------------------------------------------------------------------------------------- market regime */

/**
 * A nullable [lo, hi] pair (field + its `pair`) edited as one range slider: the slider's ends mean "no bound"
 * (null). A toggle reveals it; switching off clears both bounds.
 */
function RangeGuard({ k, f }: OverrideProps) {
  const { c, patch } = useCfg()
  const meta = useStore((s) => s.meta)
  const ticker = useStore((s) => s.ticker)
  const { scope } = useCfg()
  const kLo = k as ConfigKey
  const kHi = f!.pair as ConfigKey
  const spec = f as FieldSpec
  const { min, max, step } = spec
  const fmt = (v: number) => num(v, v % 1 ? decimals(step) : 0)
  const label = f!.override_label ?? f!.label
  const isIndex = !!meta?.index_tickers?.[c.ticker] || (scope === 'options' && ticker?.kind === 'index')
  const hint = k === 'iv_rank_min' ? `${c.ticker} ${f!.hint}${isIndex ? ' (SPX: none before 2027)' : ''}` : f!.hint
  const lo = c[kLo] as number | null
  const hi = c[kHi] as number | null
  const isSet = lo !== null || hi !== null
  const [open, setOpen] = useState(isSet)
  const on = open || isSet
  const a = lo ?? min
  const b = hi ?? max
  const text = lo === null && hi === null ? 'any' : lo === null ? `≤ ${fmt(b)}` : hi === null ? `≥ ${fmt(a)}` : `${fmt(a)}–${fmt(b)}`
  return (
    <div className={cx('rounded-lg transition-colors', on && 'bg-panel-2/60')}>
      <div className="flex items-center justify-between gap-3">
        <div className="min-w-0" title={f!.help}>
          <div className={cx('text-sm', on ? 'text-fg' : 'text-muted')}>{label}</div>
          <div className="text-xs text-faint">{hint}</div>
        </div>
        <div className="flex items-center gap-2">
          {on && <span className="text-sm text-muted tabular-nums">{text}</span>}
          <Toggle
            checked={on}
            label={`Enable ${label}`}
            onChange={(v) => {
              setOpen(v)
              patch((v ? { [kLo]: spec.onDefault ?? min, [kHi]: null } : { [kLo]: null, [kHi]: null }) as Partial<Config>)
            }}
          />
        </div>
      </div>
      {on && (
        <div className="fade-in px-1 pb-1">
          <DualRange
            label={label}
            lo={a}
            hi={b}
            min={min}
            max={max}
            step={step}
            onChange={(x, y) => patch({ [kLo]: x <= min ? null : x, [kHi]: y >= max ? null : y } as Partial<Config>)}
          />
          <div className="flex justify-between text-[11px] text-faint tabular-nums">
            <span>{fmt(min)} = no min</span>
            <span>{fmt(max)} = no max</span>
          </div>
        </div>
      )}
    </div>
  )
}

const EVENT_KINDS: EventKind[] = ['FOMC', 'CPI', 'NFP']
const EVENT_HINT: Record<EventKind, string> = {
  FOMC: 'Fed rate decision (scheduled meetings)',
  CPI: 'Consumer price index release',
  NFP: 'Jobs report (non-farm payrolls)',
}

function EventGuard({ f }: OverrideProps) {
  const { c, patch } = useCfg()
  const isSet = c.avoid_events.length > 0
  const [open, setOpen] = useState(isSet)
  const on = open || isSet
  const sessions = typeof c.event_window === 'number'
  return (
    <div className={cx('rounded-lg transition-colors', on && 'bg-panel-2/60')}>
      <div className="flex items-center justify-between gap-3">
        <div className="min-w-0" title={f?.help}>
          <div className={cx('text-sm', on ? 'text-fg' : 'text-muted')}>{f?.label}</div>
          <div className="text-xs text-faint">{f?.hint}</div>
        </div>
        <Toggle
          checked={on}
          label={`Enable ${f?.label}`}
          onChange={(v) => {
            setOpen(v)
            patch({ avoid_events: v ? ['FOMC', 'CPI'] : [] })
          }}
        />
      </div>
      {on && (
        <div className="fade-in flex flex-col gap-2.5 pt-1 pb-1">
          <div className="flex flex-wrap gap-2" role="group" aria-label="Events to avoid">
            {EVENT_KINDS.map((k) => {
              const active = c.avoid_events.includes(k)
              return (
                <Chip
                  key={k}
                  active={active}
                  onClick={() =>
                    patch({ avoid_events: EVENT_KINDS.filter((x) => (x === k ? !active : c.avoid_events.includes(x))) })
                  }
                >
                  <span title={EVENT_HINT[k]}>{k}</span>
                </Chip>
              )
            })}
          </div>
          <Segmented
            label="Event window"
            size="sm"
            value={sessions ? 'n' : 'exp'}
            onChange={(v) => patch({ event_window: v === 'exp' ? 'before_expiry' : 3 })}
            options={[
              { value: 'exp', label: 'Before expiry' },
              { value: 'n', label: 'Next N sessions' },
            ]}
          />
          {sessions ? (
            <div className="flex items-center justify-between gap-3">
              <div className="text-xs text-faint">No release within the next N sessions after entry</div>
              <NumberInput
                value={c.event_window as number}
                onChange={(v) => patch({ event_window: v })}
                spec={{ label: 'Sessions', short: 'N', min: 1, max: 60, step: 1, int: true, hardMax: 252 }}
                ariaLabel="Event window sessions"
              />
            </div>
          ) : (
            <div className="text-xs text-faint">No release between entry and expiration</div>
          )}
        </div>
      )}
    </div>
  )
}

/* ----------------------------------------------------------------------------------------- size notes */

function OverlaySizeNote() {
  return (
    <p className="text-xs leading-relaxed text-faint">
      Capital, margin model and stress move come from the portfolio (step 3). Buying power here is the shared
      account’s margin excess after the shares’ requirement.
    </p>
  )
}

function CoveredFixedWarning() {
  const { c, set } = useCfg()
  if (c.sizing !== 'fixed') return null
  return (
    <div className="flex items-center justify-between gap-3 rounded-md border border-warn/40 bg-warn/10 px-2.5 py-2 text-xs text-fg">
      <span>
        Fixed sizing caps each trade at {c.fixed_qty} contract{c.fixed_qty === 1 ? '' : 's'}.
      </span>
      <button
        type="button"
        onClick={() => set('sizing', 'bp_pct')}
        className="min-h-8 shrink-0 rounded-md px-2 text-accent hover:bg-accent-soft"
      >
        Remove cap
      </button>
    </div>
  )
}

export const OPTION_OVERRIDES: Overrides = {
  structure: StructurePicker,
  dte_window: DteWindow,
  date_range: DateRange,
  range_guard: RangeGuard,
  event_guard: EventGuard,
  '@overlay_size_note': OverlaySizeNote,
  '@covered_fixed_warning': CoveredFixedWarning,
}
