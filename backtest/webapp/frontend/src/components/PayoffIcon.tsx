import type { LegSpec } from '../types'

/** Strikes for a schematic payoff: main legs 10 from spot (50), wings 10 further out. */
function strikeOf(l: LegSpec): number {
  const out = l.role === 'wing' ? 20 : 10
  return l.kind === 'P' ? 50 - out : 50 + out
}

function value(kind: 'P' | 'C', k: number, s: number) {
  return kind === 'P' ? Math.max(k - s, 0) : Math.max(s - k, 0)
}

/** Rough option price: intrinsic plus a time value that decays away from the money. */
function price(kind: 'P' | 'C', k: number) {
  return value(kind, k, 50) + 7 * Math.exp(-Math.abs(k - 50) / 9)
}

/** A ratio spread's legs with its short leg at -ratio_shorts (the meta legs carry the default 2). */
export function withRatio(legs: LegSpec[], ratio: number): LegSpec[] {
  return legs.map((l) => (l.side < -1 ? { ...l, side: -ratio } : l))
}

/** A box spread's schematic strikes: K1 = 40 < K2 = 60, the call's main leg and the put's wing at K1, the call's wing
 * and the put's main at K2 (the meta legs carry roles only). Its payoff is flat: the width minus the debit. */
function boxStrike(l: LegSpec): number {
  return (l.kind === 'C') === (l.role === 'main') ? 40 : 60
}

/** Expiry payoff of the structure over spot 15..85, normalized to the box. Each leg counts `side` contracts, so a
 * ratio spread's extra short shows as the naked slope beyond the short strike (below it for puts, above for calls).
 * `box`: a box spread, a flat line just above zero (long: the interest earned) or just below (short: paid). */
export function payoffPath(legs: LegSpec[], w = 44, h = 26, box = false): { line: string; zeroY: number } {
  const K = box ? boxStrike : strikeOf
  const longBox = (legs.find((l) => l.kind === 'C' && l.role === 'main')?.side ?? 1) > 0
  const carry = !box ? 0 : longBox ? 1 : -1
  // debit spreads: the long leg is "main", the short one is the wing, which sits further OTM
  const credit = -legs.reduce((a, l) => a + l.side * price(l.kind, K(l)), 0) + carry
  const xs: number[] = []
  const ys: number[] = []
  for (let s = 15; s <= 85; s += 0.5) {
    xs.push(s)
    // a calendar's far leg still has time value when the near one expires: a tent around the strike
    ys.push(legs.reduce((a, l) => a + l.side * (value(l.kind, K(l), s)
      + (l.role === 'far' ? 7 * Math.exp(-Math.abs(K(l) - s) / 9) : 0)), 0) + credit)
  }
  const lo = Math.min(...ys, 0)
  const hi = Math.max(...ys, 0)
  // clip unlimited sides so the shape reads well
  const span = hi - lo || 1
  const pad = 2
  const X = (s: number) => pad + ((s - 15) / 70) * (w - 2 * pad)
  const Y = (v: number) => pad + (1 - (v - lo) / span) * (h - 2 * pad)
  const line = xs.map((s, i) => `${i ? 'L' : 'M'}${X(s).toFixed(1)},${Y(ys[i]).toFixed(1)}`).join('')
  return { line, zeroY: Y(0) }
}

export function PayoffIcon({ legs, active, className, box }: {
  legs: LegSpec[]
  active?: boolean
  className?: string
  /** a box spread (flat payoff on two strikes) */
  box?: boolean
}) {
  const w = 44
  const h = 26
  const { line, zeroY } = payoffPath(legs, w, h, box)
  return (
    <svg viewBox={`0 0 ${w} ${h}`} className={className} aria-hidden="true">
      <line x1="1" x2={w - 1} y1={zeroY} y2={zeroY} stroke="var(--faint)" strokeWidth="0.8" strokeDasharray="2 2" />
      <path
        d={line}
        fill="none"
        stroke={active ? 'var(--accent)' : 'var(--muted)'}
        strokeWidth="1.8"
        strokeLinejoin="round"
        strokeLinecap="round"
      />
    </svg>
  )
}
