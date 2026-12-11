const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
export { MONTHS }

const isNum = (x: unknown): x is number => typeof x === 'number' && Number.isFinite(x)

export const DASH = '—'

/** $1,234 (no cents by default). */
export function money(x: number | null | undefined, digits = 0): string {
  if (!isNum(x)) return DASH
  const s = Math.abs(x).toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits })
  return `${x < 0 ? '-' : ''}$${s}`
}

/** Signed money: +$1,234 / -$1,234. */
export function smoney(x: number | null | undefined, digits = 0): string {
  if (!isNum(x)) return DASH
  return `${x > 0 ? '+' : ''}${money(x, digits)}`
}

/** Compact money: $150k, $1.2M. */
export function kmoney(x: number | null | undefined): string {
  if (!isNum(x)) return DASH
  const a = Math.abs(x)
  const sign = x < 0 ? '-' : ''
  if (a >= 1e6) return `${sign}$${(a / 1e6).toFixed(a >= 1e7 ? 0 : 1).replace(/\.0$/, '')}M`
  if (a >= 1e3) return `${sign}$${(a / 1e3).toFixed(a >= 1e4 ? 0 : 1).replace(/\.0$/, '')}k`
  return `${sign}$${a.toFixed(0)}`
}

/** Fraction -> percent: 0.0818 -> 8.18% */
export function pct(x: number | null | undefined, digits = 2): string {
  if (!isNum(x)) return DASH
  return `${(x * 100).toFixed(digits)}%`
}

/** Signed percent: +8.18% */
export function spct(x: number | null | undefined, digits = 2): string {
  if (!isNum(x)) return DASH
  const v = (x * 100).toFixed(digits)
  return `${x > 0 && Number(v) !== 0 ? '+' : ''}${v}%`
}

export function num(x: number | null | undefined, digits = 2): string {
  if (!isNum(x)) return DASH
  return x.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits })
}

export function int(x: number | null | undefined): string {
  if (!isNum(x)) return DASH
  return Math.round(x).toLocaleString('en-US')
}

/** Trim a number for display: 0.30 -> 0.3, 5 -> 5 */
export function trim(x: number, maxDigits = 4): string {
  return String(Number(x.toFixed(maxDigits)))
}

export function signClass(x: number | null | undefined): string {
  if (!isNum(x) || x === 0) return ''
  return x > 0 ? 'text-gain' : 'text-loss'
}

function parse(d: string): Date {
  const [y, m, day] = d.split('-').map(Number)
  return new Date(Date.UTC(y, (m || 1) - 1, day || 1))
}

/** "2024-11-08" -> "Nov 2024" */
export function monthYear(d: string | null | undefined): string {
  if (!d) return DASH
  const t = parse(d)
  return `${MONTHS[t.getUTCMonth()]} ${t.getUTCFullYear()}`
}

/** "2024-11-08" -> "Nov 8, 2024" */
export function longDate(d: string | null | undefined): string {
  if (!d) return DASH
  const t = parse(d)
  return `${MONTHS[t.getUTCMonth()]} ${t.getUTCDate()}, ${t.getUTCFullYear()}`
}

/** "2024-11-08" -> "Nov 8 '24" */
export function shortDate(d: string | null | undefined): string {
  if (!d) return DASH
  const t = parse(d)
  return `${MONTHS[t.getUTCMonth()]} ${t.getUTCDate()} '${String(t.getUTCFullYear()).slice(2)}`
}

export function addYears(d: string, years: number): string {
  const t = parse(d)
  t.setUTCFullYear(t.getUTCFullYear() + years)
  return t.toISOString().slice(0, 10)
}

export function relTime(iso: string): string {
  const t = new Date(iso).getTime()
  if (!Number.isFinite(t)) return ''
  const s = (Date.now() - t) / 1000
  if (s < 60) return 'just now'
  if (s < 3600) return `${Math.floor(s / 60)}m ago`
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`
  if (s < 86400 * 7) return `${Math.floor(s / 86400)}d ago`
  return longDate(iso.slice(0, 10))
}
