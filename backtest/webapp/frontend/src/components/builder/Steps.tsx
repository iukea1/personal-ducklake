import { useMemo, type ComponentType } from 'react'
import { useStore } from '../../store'
import { useCfg } from './cfg'
import { fmtField, MARGIN_LABEL, META } from '../../lib/fields'
import { kmoney, monthYear } from '../../lib/format'
import type { Config, PremiumMode, Structure } from '../../types'
import { OPTION_OVERRIDES, useStructure } from './overrides'
import { changedKeys, SchemaGroup, type Binding } from './schema'

export { DateInput, useStructure } from './overrides'

/**
 * The options builder steps, generated from the field metadata (optlab/fieldmeta.py `GROUPS`, served by
 * /api/meta). The bespoke parts (structure picker, DTE window, date range, regime ranges, macro events) are the
 * named overrides in overrides.tsx.
 */

export interface StepDef {
  id: string
  title: string
  short: string
  C: ComponentType
}

/** The options config (or the overlay's, inside OverlayCfg) as a generated-form binding. */
export function useOptionsBinding(): Binding {
  const { c, set, patch, opt, scope } = useCfg()
  const defaults = useStore((s) => s.meta?.defaults)
  const structure = useStructure()
  return useMemo(
    () => ({
      values: c as unknown as Record<string, unknown>,
      defaults: (defaults ?? {}) as unknown as Record<string, unknown>,
      set: (k, v) => set(k as keyof Config, v as never),
      patch: (p) => patch(p as Partial<Config>),
      toggle: (k, on) => opt(k as keyof Config, on),
      scope,
      structure,
    }),
    [c, defaults, set, patch, opt, scope, structure],
  )
}

function OptionsStep({ id }: { id: string }) {
  const b = useOptionsBinding()
  const g = META.groups.find((x) => x.id === id)
  if (!g) return null
  return <SchemaGroup g={g} fields={META.options} b={b} overrides={OPTION_OVERRIDES} />
}

const stepCache = new Map<string, StepDef>()

/** The builder steps, in metadata order (stable component identities across calls). */
export function optionSteps(): StepDef[] {
  return META.groups
    .filter((g) => g.builder !== false)
    .map((g) => {
      let s = stepCache.get(g.id)
      if (!s || s.title !== g.title) {
        const C = () => <OptionsStep id={g.id} />
        C.displayName = `Step_${g.id}`
        s = { id: g.id, title: g.title, short: g.short, C }
        stepCache.set(g.id, s)
      }
      return s
    })
}

/** Per step: does it hold a setting that differs from the defaults? */
export function useOptionsDirty(): (id: string) => boolean {
  const b = useOptionsBinding()
  return (id) => {
    const g = META.groups.find((x) => x.id === id)
    return !!g && changedKeys(g, META.options, b).length > 0
  }
}

/* ----------------------------------------------------------------------------------------- summaries */

export const PREMIUM_LABEL: Record<PremiumMode, string> = {
  reinvest: 'Reinvest',
  money_market: 'Money market',
  pool: 'Pool',
}

export function stepSummary(id: string, c: Config, st?: Structure, scope: 'options' | 'overlay' = 'options'): string {
  const has = (k: 'P' | 'C') => !!st?.legs.some((l) => l.role === 'main' && l.kind === k)
  const hasWing = !!st?.legs.some((l) => l.role === 'wing')
  const parts: (string | false | null)[] = []
  switch (id) {
    case 'strategy':
      return c.structure
    case 'strikes':
      if (c.structure.endsWith('box spread')) {       // strikes by width, no deltas; how the legs are priced
        parts.push(`${c.wing_width}-pt box`)
        parts.push(c.box_pricing === 'closes' ? 'market closes' : `T+${c.box_rate_spread_bps ?? 0}bp (modeled)`)
      }
      else {
        if (has('P')) parts.push(`${Math.round(c.put_delta * 100)}Δ put`)
        if (has('C')) parts.push(`${Math.round(c.call_delta * 100)}Δ call`)
        if (hasWing) parts.push(c.wing_mode === 'width' ? `$${c.wing_width} wing` : `${Math.round(c.wing_delta * 100)}Δ wing`)
      }
      if (c.structure.endsWith('ratio spread')) parts.push(`1x${c.ratio_shorts}`)
      parts.push(`${c.target_dte} DTE`)
      parts.push(c.entry_freq === 'every_n' ? `every ${c.every_n}` : c.entry_freq)
      if (scope === 'options') parts.push(`${monthYear(c.start)} → ${monthYear(c.end)}`)
      break
    case 'exits':
      if (c.take_profit_pct !== null) parts.push(`TP ${c.take_profit_pct}%`)
      if (c.stop_loss_pct !== null) parts.push(`SL ${c.stop_loss_pct}%`)
      if ((c.trailing_stop_pct ?? null) !== null) parts.push(`trail ${fmtField('trailing_stop_pct', c.trailing_stop_pct)}`)
      if (c.exit_at_dte !== null) parts.push(`DTE ≤ ${c.exit_at_dte}`)
      if (c.exit_sessions_before_expiry) parts.push(`${c.exit_sessions_before_expiry}d before exp`)
      else if (c.exit_at_dte === null) parts.push('hold to expiry')
      if (c.max_hold_days !== null) parts.push(`max ${c.max_hold_days}d`)
      if (c.exit_on_breach) parts.push('breach')
      if (c.roll_on) parts.push(`roll ${c.roll_on}`)
      break
    case 'size':
      if (scope === 'options') parts.push(kmoney(c.capital), MARGIN_LABEL[c.margin_model])
      if (st?.portfolio_only) {
        parts.push(
          c.cc_underlyings === 'all' || !c.cc_underlyings ? 'all holdings' : c.cc_underlyings.join(', '),
          '1 call / 100 sh',
          c.called_away === 'cash' ? 'keep cash' : c.called_away === 'rebuy_margin' ? 'rebuy on margin' : 'rebuy from cash',
        )
        if (c.cc_round_lots) parts.push('round lots')
        if (c.min_strike_vs_basis !== null && c.min_strike_vs_basis !== undefined)
          parts.push(`K ≥ basis${c.min_strike_vs_basis ? ` +${Math.round(c.min_strike_vs_basis * 100)}%` : ''}`)
        if (c.max_contracts !== null) parts.push(`≤${c.max_contracts}`)
        if (c.sizing === 'fixed') parts.push(`≤${c.fixed_qty} (fixed)`)
        break
      }
      parts.push(
        c.sizing === 'bp_pct'
          ? `${fmtField('bp_pct', c.bp_pct)} BP`
          : c.sizing === 'fixed'
            ? `${c.fixed_qty} contract${c.fixed_qty === 1 ? '' : 's'}`
            : `${fmtField('risk_pct', c.risk_pct)} risk`,
      )
      if (c.max_contracts !== null) parts.push(`≤${c.max_contracts}`)
      if (c.premium && c.premium !== 'reinvest') parts.push(c.premium === 'pool' ? 'pool premium' : 'premium → MM')
      break
    case 'guard':
      parts.push(`BP ≤ ${fmtField('max_bp_util', c.max_bp_util)}`)
      if (c.max_open !== null) parts.push(`${c.max_open} open`)
      if (c.dd_pause_pct !== null) parts.push(`DD ${c.dd_pause_pct}%`)
      if ((c.portfolio_dd_stop ?? null) !== null) parts.push(`stop at ${fmtField('portfolio_dd_stop', c.portfolio_dd_stop)} DD`)
      if (c.iv_min !== null || c.iv_max !== null) parts.push('IV')
      if (c.trend_sma !== null) parts.push(`SMA${c.trend_sma}`)
      if (c.avoid_earnings) parts.push('no earnings')
      if (c.min_credit) parts.push(`≥$${c.min_credit}`)
      if ((c.vix_min ?? null) !== null || (c.vix_max ?? null) !== null)
        parts.push(
          c.vix_min !== null && c.vix_max !== null
            ? `VIX ${c.vix_min}–${c.vix_max}`
            : c.vix_min !== null
              ? `VIX ≥ ${c.vix_min}`
              : `VIX ≤ ${c.vix_max}`,
        )
      if (c.require_contango) parts.push('contango')
      if ((c.vix_pct_max ?? null) !== null) parts.push(`VIX pct ≤ ${c.vix_pct_max}`)
      if ((c.iv_rank_min ?? null) !== null || (c.iv_rank_max ?? null) !== null) parts.push('IV rank')
      if (c.avoid_events?.length)
        parts.push(`no ${c.avoid_events.join('/')}${typeof c.event_window === 'number' ? ` ${c.event_window}s` : ''}`)
      if ((c.max_name_exposure ?? null) !== null) parts.push(`name ≤ ${fmtField('max_name_exposure', c.max_name_exposure)}`)
      if ((c.max_sector_exposure ?? null) !== null) parts.push(`sector ≤ ${fmtField('max_sector_exposure', c.max_sector_exposure)}`)
      break
    case 'costs':
      parts.push(`${fmtField('fee_pct', c.fee_pct)} fee`)
      if (c.commission) parts.push(`$${c.commission} comm`)
      if (c.slippage_pct) parts.push(`${fmtField('slippage_pct', c.slippage_pct)} slip`)
      if ((c.max_volume_pct ?? null) !== null) parts.push(`${fmtField('max_volume_pct', c.max_volume_pct)} vol cap`)
      if (c.impact_coef) parts.push(`impact ${c.impact_coef}`)
      if (c.early_assignment === 'rule') parts.push('early assignment')
      if (c.interest_on_cash && scope === 'options') parts.push('interest')
      if (c.rate_match === 'short') parts.push('1M rate')
      if (c.pricing_model === 'binomial') parts.push('American')
      if (c.split_handling === 'stale') parts.push('stale splits')
      break
  }
  return parts.filter(Boolean).join(' · ')
}
