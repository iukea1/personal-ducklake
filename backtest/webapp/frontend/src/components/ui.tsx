import { useEffect, useId, useState, type ReactNode } from 'react'
import { decimals, type FieldSpec } from '../lib/fields'

export function cx(...c: (string | false | null | undefined)[]) {
  return c.filter(Boolean).join(' ')
}

/* ----------------------------------------------------------------------------------------- icons */

type IconName =
  | 'refresh' | 'sun' | 'moon' | 'history' | 'play' | 'close' | 'chev' | 'trash' | 'download' | 'check'
  | 'info' | 'warn' | 'search' | 'reset' | 'compare' | 'calendar' | 'plus' | 'spark' | 'open' | 'apply' | 'stop'

const PATHS: Record<IconName, ReactNode> = {
  refresh: <path d="M20 11a8 8 0 1 0-2.3 5.7M20 4v7h-7" />,
  sun: (
    <>
      <circle cx="12" cy="12" r="4" />
      <path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" />
    </>
  ),
  moon: <path d="M20 14.5A8 8 0 1 1 9.5 4a6.5 6.5 0 0 0 10.5 10.5z" />,
  history: (
    <>
      <path d="M3 12a9 9 0 1 0 3-6.7L3 8" />
      <path d="M3 3v5h5M12 7v5l3 2" />
    </>
  ),
  play: <path d="M7 4.5v15l12.5-7.5z" fill="currentColor" stroke="none" />,
  close: <path d="M6 6l12 12M18 6L6 18" />,
  chev: <path d="M6 9l6 6 6-6" />,
  trash: <path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13" />,
  download: <path d="M12 4v11m0 0l-4.5-4.5M12 15l4.5-4.5M5 20h14" />,
  check: <path d="M5 12.5l4.5 4.5L19 7.5" />,
  info: (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="M12 11v6M12 7.5v.5" />
    </>
  ),
  warn: <path d="M12 3l10 18H2zM12 10v5M12 18v.5" />,
  search: (
    <>
      <circle cx="11" cy="11" r="7" />
      <path d="M20 20l-4-4" />
    </>
  ),
  reset: <path d="M4 12a8 8 0 1 0 2.3-5.7M4 4v5h5" />,
  compare: <path d="M4 18l5-6 4 3 7-9M4 6h4M16 18h4" />,
  plus: <path d="M12 5v14M5 12h14" />,
  spark: (
    <path
      d="M12 2.5c.7 5 3.5 8.3 9 9.5-5.5 1.2-8.3 4.5-9 9.5-.7-5-3.5-8.3-9-9.5 5.5-1.2 8.3-4.5 9-9.5z"
      fill="currentColor"
      stroke="none"
    />
  ),
  open: <path d="M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5" />,
  apply: <path d="M3 12h12m0 0l-4.5-4.5M15 12l-4.5 4.5M20 4v16" />,
  stop: <rect x="6.5" y="6.5" width="11" height="11" rx="2" fill="currentColor" stroke="none" />,
  calendar: (
    <>
      <rect x="3.5" y="5" width="17" height="15" rx="2" />
      <path d="M3.5 10h17M8 3v4M16 3v4" />
    </>
  ),
}

export function Icon({ name, className = 'size-4' }: { name: IconName; className?: string }) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.8}
      strokeLinecap="round"
      strokeLinejoin="round"
      className={className}
      aria-hidden="true"
    >
      {PATHS[name]}
    </svg>
  )
}

export function Spinner({ className = 'size-4' }: { className?: string }) {
  return (
    <svg viewBox="0 0 24 24" className={cx('animate-spin', className)} aria-hidden="true">
      <circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" strokeOpacity="0.25" strokeWidth="3" />
      <path d="M21 12a9 9 0 0 0-9-9" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" />
    </svg>
  )
}

/* ----------------------------------------------------------------------------------------- buttons */

type BtnVariant = 'primary' | 'ghost' | 'subtle' | 'danger'

export function Button({
  variant = 'subtle',
  className,
  children,
  ...rest
}: React.ButtonHTMLAttributes<HTMLButtonElement> & { variant?: BtnVariant }) {
  const v = {
    primary: 'bg-accent text-on-accent hover:bg-accent-strong font-semibold shadow-sm',
    subtle: 'bg-raised text-fg hover:bg-line border border-line',
    ghost: 'text-muted hover:text-fg hover:bg-raised',
    danger: 'text-neg hover:bg-neg-soft',
  }[variant]
  return (
    <button
      type="button"
      className={cx(
        'inline-flex min-h-10 items-center justify-center gap-2 rounded-lg px-3 text-sm transition-colors duration-150 disabled:cursor-not-allowed disabled:opacity-50 sm:min-h-9',
        v,
        className,
      )}
      {...rest}
    >
      {children}
    </button>
  )
}

/* ----------------------------------------------------------------------------------------- inputs */

export function Toggle({
  checked,
  onChange,
  label,
  disabled,
}: {
  checked: boolean
  onChange: (v: boolean) => void
  label: string
  disabled?: boolean
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className="group relative inline-flex h-10 w-11 shrink-0 items-center justify-center disabled:opacity-50 sm:h-8"
    >
      <span
        className={cx(
          'h-5 w-9 rounded-full transition-colors duration-150',
          checked ? 'bg-accent' : 'bg-line-strong',
        )}
      />
      <span
        className={cx(
          'absolute top-1/2 size-4 -translate-y-1/2 rounded-full bg-white shadow transition-transform duration-150',
          checked ? 'translate-x-2' : '-translate-x-2',
        )}
      />
    </button>
  )
}

/** A full-width row: label (+hint) on the left, switch on the right. */
export function ToggleRow({
  label,
  hint,
  info,
  checked,
  onChange,
}: {
  label: string
  hint?: string
  /** longer help, shown as the label's tooltip */
  info?: string
  checked: boolean
  onChange: (v: boolean) => void
}) {
  return (
    <div className="flex items-center justify-between gap-3">
      <div className="min-w-0" title={info}>
        <div className="text-sm text-fg">{label}</div>
        {hint && <div className="text-xs text-faint">{hint}</div>}
      </div>
      <Toggle checked={checked} onChange={onChange} label={label} />
    </div>
  )
}

export function Segmented<T extends string>({
  value,
  options,
  onChange,
  label,
  size = 'md',
}: {
  value: T
  options: { value: T; label: string }[]
  onChange: (v: T) => void
  label: string
  size?: 'sm' | 'md'
}) {
  return (
    <div role="radiogroup" aria-label={label} className="flex w-full rounded-lg border border-line bg-panel-2 p-0.5">
      {options.map((o) => (
        <button
          key={o.value}
          type="button"
          role="radio"
          aria-checked={value === o.value}
          onClick={() => onChange(o.value)}
          className={cx(
            'min-w-0 flex-1 truncate rounded-md px-2 transition-colors duration-150',
            size === 'sm' ? 'min-h-9 text-xs sm:min-h-7' : 'min-h-10 text-[13px] sm:min-h-8',
            value === o.value ? 'bg-raised font-medium text-fg shadow-sm ring-1 ring-line-strong' : 'text-muted hover:text-fg',
          )}
        >
          {o.label}
        </button>
      ))}
    </div>
  )
}

/** Number input that edits in display units (scale) and commits on blur / Enter. */
export function NumberInput({
  value,
  onChange,
  spec,
  className,
  ariaLabel,
  width = 'w-20',
}: {
  value: number
  onChange: (v: number) => void
  spec: FieldSpec
  className?: string
  ariaLabel: string
  width?: string
}) {
  const scale = spec.scale ?? 1
  const digits = spec.int ? 0 : Math.max(decimals(spec.step * scale), 0)
  const show = (v: number, group = true) => {
    if (!Number.isFinite(v)) return ''
    const d = Number((v * scale).toFixed(digits + 1))
    return group && Math.abs(d) >= 10000 ? d.toLocaleString('en-US', { maximumFractionDigits: digits + 1 }) : String(d)
  }
  const [text, setText] = useState(show(value))
  const [focused, setFocused] = useState(false)
  // only an outside value change rewrites the text: re-rendering it on focus (ungrouping "150,000") reset the
  // caret, so a tab-in/select-all followed by typing appended ("150000" + "62000" → clamped to the hard max)
  useEffect(() => {
    setText(show(value, !focused))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value])
  const commit = () => {
    const n = Number(text.replace(/[$,%\s]/g, ''))
    if (!Number.isFinite(n) || text.trim() === '') {
      setText(show(value))
      return
    }
    let v = n / scale
    const lo = spec.hardMin ?? spec.min
    const hi = spec.hardMax ?? spec.max
    v = Math.min(Math.max(v, lo), hi)
    if (spec.int) v = Math.round(v)
    v = Number(v.toFixed(10))
    onChange(v)
    setText(show(v))
  }
  const pre = spec.prefix
  const suf = spec.suffix?.startsWith('%') ? '%' : spec.unit
  return (
    <label
      className={cx(
        'flex h-10 items-center rounded-md border border-line bg-panel-2 px-2 text-sm transition-colors focus-within:border-accent focus-within:ring-2 focus-within:ring-accent-soft sm:h-8',
        width,
        className,
      )}
    >
      {pre && <span className="text-faint">{pre}</span>}
      <input
        aria-label={ariaLabel}
        inputMode={spec.int ? 'numeric' : 'decimal'}
        className="w-full min-w-0 bg-transparent text-right tabular-nums text-fg outline-none focus-visible:outline-none"
        value={text}
        onFocus={() => setFocused(true)}
        onChange={(e) => setText(e.target.value)}
        onBlur={() => {
          setFocused(false)
          commit()
        }}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && !(e.metaKey || e.ctrlKey)) (e.target as HTMLInputElement).blur()
          if (e.key === 'Escape') {
            setText(show(value))
            ;(e.target as HTMLInputElement).blur()
          }
        }}
      />
      {suf && <span className="pl-0.5 text-faint">{suf}</span>}
    </label>
  )
}

function fillPct(v: number, min: number, max: number) {
  return `${Math.min(100, Math.max(0, ((v - min) / (max - min)) * 100))}%`
}

/** Label + editable number on one line, slider below. */
export function SliderField({
  label,
  hint,
  info,
  value,
  onChange,
  spec,
  min,
  max,
}: {
  label: string
  hint?: string
  info?: string
  value: number
  onChange: (v: number) => void
  spec: FieldSpec
  min?: number
  max?: number
}) {
  const id = useId()
  const lo = min ?? spec.min
  const hi = max ?? spec.max
  const clamped = Math.min(Math.max(value, lo), hi)
  return (
    <div>
      <div className="flex items-center justify-between gap-3">
        <label htmlFor={id} className="min-w-0 text-sm text-fg" title={info}>
          {label}
          {hint && <span className="block text-xs text-faint">{hint}</span>}
        </label>
        <NumberInput value={value} onChange={onChange} spec={spec} ariaLabel={label} />
      </div>
      <input
        id={id}
        type="range"
        className="range mt-1"
        min={lo}
        max={hi}
        step={spec.step}
        value={clamped}
        style={{ ['--fill' as string]: fillPct(clamped, lo, hi) }}
        onChange={(e) => onChange(Number(e.target.value))}
      />
    </div>
  )
}

/** A nullable field: a toggle reveals the slider (or a bare number input when `bare`). */
export function OptionalField({
  label,
  hint,
  info,
  value,
  onToggle,
  onChange,
  spec,
  bare,
}: {
  label: string
  hint?: string
  info?: string
  value: number | null
  onToggle: (on: boolean) => void
  onChange: (v: number) => void
  spec: FieldSpec
  bare?: boolean
}) {
  const on = value !== null && value !== undefined
  return (
    <div className={cx('rounded-lg transition-colors', on && 'bg-panel-2/60')}>
      <div className="flex items-center justify-between gap-3">
        <div className="min-w-0" title={info}>
          <div className={cx('text-sm', on ? 'text-fg' : 'text-muted')}>{label}</div>
          {hint && <div className="text-xs text-faint">{hint}</div>}
        </div>
        <div className="flex items-center gap-1">
          {on && bare && <NumberInput value={value} onChange={onChange} spec={spec} ariaLabel={label} />}
          <Toggle checked={on} onChange={onToggle} label={`Enable ${label}`} />
        </div>
      </div>
      {on && !bare && (
        <div className="fade-in flex items-center gap-3 pb-1">
          <input
            type="range"
            aria-label={label}
            className="range"
            min={spec.min}
            max={spec.max}
            step={spec.step}
            value={Math.min(Math.max(value, spec.min), spec.max)}
            style={{ ['--fill' as string]: fillPct(value, spec.min, spec.max) }}
            onChange={(e) => onChange(Number(e.target.value))}
          />
          <NumberInput value={value} onChange={onChange} spec={spec} ariaLabel={`${label} value`} />
        </div>
      )}
    </div>
  )
}

/** Two-thumb range slider for [lo, hi]. */
export function DualRange({
  lo,
  hi,
  min,
  max,
  step = 1,
  onChange,
  label,
}: {
  lo: number
  hi: number
  min: number
  max: number
  step?: number
  onChange: (lo: number, hi: number) => void
  label: string
}) {
  const a = Math.min(Math.max(lo, min), max)
  const b = Math.min(Math.max(hi, min), max)
  return (
    <div className="dual">
      <div className="track" />
      <div className="fill" style={{ left: fillPct(a, min, max), right: `calc(100% - ${fillPct(b, min, max)})` }} />
      <input
        type="range"
        aria-label={`${label} minimum`}
        min={min}
        max={max}
        step={step}
        value={a}
        onChange={(e) => onChange(Math.min(Number(e.target.value), b - step), hi)}
        style={{ zIndex: a > max - (max - min) * 0.1 ? 5 : 3 }}
      />
      <input
        type="range"
        aria-label={`${label} maximum`}
        min={min}
        max={max}
        step={step}
        value={b}
        onChange={(e) => onChange(lo, Math.max(Number(e.target.value), a + step))}
        style={{ zIndex: 4 }}
      />
    </div>
  )
}

export function FieldLabel({ children, hint, info }: { children: ReactNode; hint?: string; info?: string }) {
  return (
    <div className="mb-1.5" title={info}>
      <div className="text-sm text-fg">{children}</div>
      {hint && <div className="text-xs text-faint">{hint}</div>}
    </div>
  )
}

/* ----------------------------------------------------------------------------------------- display */

export function Card({ children, className }: { children: ReactNode; className?: string }) {
  return <section className={cx('rounded-xl border border-line bg-panel', className)}>{children}</section>
}

export function CardHeader({ title, right, sub }: { title: ReactNode; right?: ReactNode; sub?: ReactNode }) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 px-4 pt-3.5 pb-2">
      <div className="min-w-0">
        <h3 className="text-sm font-semibold text-fg">{title}</h3>
        {sub && <div className="text-xs text-faint">{sub}</div>}
      </div>
      {right}
    </div>
  )
}

export function Tile({
  label,
  value,
  sub,
  tone,
  className,
  wrapSub,
  title,
}: {
  label: ReactNode
  value: ReactNode
  sub?: ReactNode
  tone?: 'pos' | 'neg' | ''
  className?: string
  wrapSub?: boolean
  /** hover text for the whole tile */
  title?: string
}) {
  return (
    <div className={cx('min-w-0 rounded-lg border border-line bg-panel-2 px-3 py-2.5', className)} title={title}>
      <div className="truncate text-[11px] font-medium tracking-wide text-faint uppercase">{label}</div>
      <div
        className={cx(
          'mt-0.5 truncate text-lg leading-tight font-semibold tabular-nums',
          tone === 'pos' ? 'text-pos' : tone === 'neg' ? 'text-neg' : 'text-fg',
        )}
      >
        {value}
      </div>
      {sub && <div className={cx('mt-0.5 text-xs text-muted', wrapSub ? 'line-clamp-2' : 'truncate')}>{sub}</div>}
    </div>
  )
}

export function Chip({
  active,
  children,
  onClick,
  className,
}: {
  active?: boolean
  children: ReactNode
  onClick?: () => void
  className?: string
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={active}
      className={cx(
        'inline-flex min-h-9 shrink-0 items-center gap-1.5 rounded-full border px-3 text-xs whitespace-nowrap transition-colors duration-150 sm:min-h-7',
        active
          ? 'border-accent bg-accent-soft text-fg'
          : 'border-line bg-panel-2 text-muted hover:border-line-strong hover:text-fg',
        className,
      )}
    >
      {children}
    </button>
  )
}

export function Skeleton({ className }: { className?: string }) {
  return <div className={cx('skeleton', className)} />
}

export function Banner({ tone = 'warn', children }: { tone?: 'warn' | 'error' | 'info'; children: ReactNode }) {
  const t = {
    warn: 'border-warn/40 bg-warn/10 text-fg',
    error: 'border-neg/40 bg-neg-soft text-fg',
    info: 'border-line bg-panel-2 text-muted',
  }[tone]
  return (
    <div className={cx('flex items-start gap-2 rounded-lg border px-3 py-2.5 text-sm', t)} role="status">
      <Icon
        name={tone === 'info' ? 'info' : 'warn'}
        className={cx('mt-0.5 size-4 shrink-0', tone === 'error' ? 'text-neg' : tone === 'warn' ? 'text-warn' : '')}
      />
      <div className="min-w-0">{children}</div>
    </div>
  )
}

export function Select<T extends string>({
  value,
  options,
  onChange,
  label,
  className,
}: {
  value: T
  options: { value: T; label: string }[]
  onChange: (v: T) => void
  label: string
  className?: string
}) {
  return (
    <div className={cx('relative', className)}>
      <select
        aria-label={label}
        value={value}
        onChange={(e) => onChange(e.target.value as T)}
        className="h-10 w-full appearance-none rounded-md border border-line bg-panel-2 pr-8 pl-2.5 text-sm text-fg outline-none focus:border-accent sm:h-9"
      >
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </select>
      <Icon name="chev" className="pointer-events-none absolute top-1/2 right-2.5 size-4 -translate-y-1/2 text-faint" />
    </div>
  )
}
