import type { ButtonHTMLAttributes, ReactNode } from 'react'
import { Link } from '../lib/router'

const BTN = {
  primary: 'bg-accent text-white hover:bg-accent-ink border border-accent',
  secondary: 'bg-white text-ink border border-rule hover:border-accent hover:text-accent-ink',
  ghost: 'bg-transparent text-accent-ink border border-transparent hover:bg-accent-soft',
}
const BTN_BASE =
  'inline-flex min-h-11 items-center justify-center gap-2 rounded-lg px-4 py-2 text-[15px] font-semibold transition-colors disabled:cursor-not-allowed disabled:opacity-60'

export function Button({
  variant = 'primary',
  className = '',
  ...rest
}: { variant?: keyof typeof BTN } & ButtonHTMLAttributes<HTMLButtonElement>) {
  return <button type="button" {...rest} className={`${BTN_BASE} ${BTN[variant]} ${className}`} />
}

export function ButtonLink({
  to,
  variant = 'primary',
  className = '',
  children,
}: {
  to: string
  variant?: keyof typeof BTN
  className?: string
  children: ReactNode
}) {
  return (
    <Link to={to} className={`${BTN_BASE} ${BTN[variant]} no-underline ${className}`}>
      {children}
    </Link>
  )
}

export function Card({ children, className = '', tour }: { children: ReactNode; className?: string; tour?: string }) {
  return (
    <section data-tour={tour} className={`rounded-xl border border-rule bg-white p-4 sm:p-5 ${className}`}>
      {children}
    </section>
  )
}

export function H2({ children, sub }: { children: ReactNode; sub?: ReactNode }) {
  return (
    <div className="mb-3">
      <h2 className="text-[17px] font-semibold leading-snug text-ink">{children}</h2>
      {sub && <p className="mt-0.5 text-sm text-muted">{sub}</p>}
    </div>
  )
}

/** Every return shown carries this label (the footer keeps the formal "Hypothetical backtests" disclaimer). */
export function Hypo({ className = '' }: { className?: string }) {
  return (
    <span
      title="A hypothetical backtest: simulated trades on recorded market prices, not live trading."
      className={`inline-flex items-center rounded-md border border-warn/30 bg-warn-soft px-2 py-0.5 text-xs font-semibold text-warn ${className}`}
    >
      Simulated on real market data
    </span>
  )
}

export function Stat({
  label,
  value,
  sub,
  tone,
}: {
  label: string
  value: ReactNode
  sub?: ReactNode
  tone?: 'gain' | 'loss' | null
}) {
  const t = tone === 'gain' ? 'text-gain' : tone === 'loss' ? 'text-loss' : 'text-ink'
  return (
    <div className="rounded-lg bg-soft px-3 py-2.5">
      <div className="text-xs font-medium text-muted">{label}</div>
      <div className={`num mt-0.5 text-lg font-semibold ${t}`}>{value}</div>
      {sub && <div className="num text-xs text-muted">{sub}</div>}
    </div>
  )
}

export function Loading({ what = 'Loading' }: { what?: string }) {
  return (
    <div role="status" className="flex items-center gap-2 py-6 text-sm text-muted">
      <span className="inline-block h-4 w-4 animate-spin rounded-full border-2 border-rule border-t-accent" aria-hidden />
      {what}…
    </div>
  )
}

export function ErrorBox({ error }: { error: string }) {
  return (
    <div role="alert" className="rounded-lg border border-loss/30 bg-loss-soft px-3 py-2 text-sm text-loss">
      {error}
    </div>
  )
}

export function Note({ children, tone = 'soft' }: { children: ReactNode; tone?: 'soft' | 'warn' }) {
  const c = tone === 'warn' ? 'bg-warn-soft text-warn border-warn/30' : 'bg-soft text-muted border-rule'
  return <div className={`rounded-lg border px-3 py-2 text-sm ${c}`}>{children}</div>
}

/** A row of tabs (role=tablist); each is a real button. */
export function Tabs<T extends string>({
  tabs,
  value,
  onChange,
  label,
}: {
  tabs: { id: T; label: string; hint?: string }[]
  value: T
  onChange: (v: T) => void
  label: string
}) {
  return (
    <div role="tablist" aria-label={label} className="flex gap-1 overflow-x-auto rounded-xl bg-soft p-1">
      {tabs.map((t) => (
        <button
          key={t.id}
          type="button"
          role="tab"
          id={`tab-${t.id}`}
          aria-selected={value === t.id}
          aria-controls={`panel-${t.id}`}
          onClick={() => onChange(t.id)}
          className={`min-h-11 flex-1 whitespace-nowrap rounded-lg px-3 text-[15px] font-semibold transition-colors ${
            value === t.id ? 'bg-white text-ink shadow-sm' : 'text-muted hover:text-ink'
          }`}
        >
          {t.label}
          {t.hint && <span className="ml-1.5 hidden text-xs font-normal text-muted sm:inline">{t.hint}</span>}
        </button>
      ))}
    </div>
  )
}

export function Table({ children, label }: { children: ReactNode; label: string }) {
  return (
    <div className="relative -mx-1 overflow-x-auto" role="region" aria-label={label} tabIndex={0}>
      <table className="num w-full min-w-max border-collapse text-sm">{children}</table>
    </div>
  )
}

export const th = 'border-b border-rule px-2 py-2 text-left text-xs font-semibold text-muted'
export const thR = th + ' text-right'
export const td = 'border-b border-rule px-2 py-2 text-ink'
export const tdR = td + ' text-right'
