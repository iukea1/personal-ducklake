import { useEffect, useMemo, useState, type ReactNode } from 'react'
import { api } from '../../api'
import { useStore } from '../../store'
import { MARGIN_LABEL, META, type FieldSpec } from '../../lib/fields'
import { addYears, kmoney, monthYear, num, shortDate } from '../../lib/format'
import {
  fmtPf, holdingsString, PF_FIELDS, REBALANCE_LABEL, sumWeights,
} from '../../lib/portfolio'
import type { Holding, PfKey, PortfolioConfig, PortfolioPreset, TickerInfo } from '../../types'
import { BuilderAccordion, BuilderTabs, OptionsTabs } from '../builder/Builder'
import { OverlayCfg } from '../builder/cfg'
import { DateInput, stepSummary, type StepDef } from '../builder/Steps'
import { changedKeys, SchemaGroup, type Binding, type OverrideProps, type Overrides } from '../builder/schema'
import { usePalette } from '../EChart'
import {
  Banner, Chip, cx, FieldLabel, Icon, NumberInput, Segmented, Spinner, ToggleRow,
} from '../ui'
import { listing, SymbolSearch } from './SymbolSearch'

const P = (k: PfKey | 'weight') => PF_FIELDS[k] as FieldSpec

function usePf() {
  const pf = useStore((s) => s.pf)!
  const patch = useStore((s) => s.patchPf)
  return { pf, patch }
}

function Stack({ children }: { children: ReactNode }) {
  return <div className="flex flex-col gap-4">{children}</div>
}

/** Color of the i-th holding in the snapshot bar, the weights chart and the builder. */
export function useHoldingColors(): (i: number) => string {
  const pal = usePalette()
  return (i) => pal.series[i % pal.series.length]
}

/** True when the builder still matches the preset exactly. */
export function presetMatches(p: PortfolioPreset, pf: PortfolioConfig, overlayOn: boolean, overlayStructure?: string) {
  const h = p.portfolio.holdings ?? []
  if (h.length !== pf.holdings.length) return false
  if (h.some((x, i) => x.symbol !== pf.holdings[i].symbol || Math.abs(x.weight - pf.holdings[i].weight) > 1e-6)) return false
  if (!!p.options !== overlayOn) return false
  if (p.options?.structure && p.options.structure !== overlayStructure) return false
  for (const k of ['rebalance', 'leverage', 'margin_model', 'start', 'end', 'dividends'] as const) {
    if (p.portfolio[k] !== undefined && p.portfolio[k] !== pf[k]) return false
  }
  return true
}

/* ----------------------------------------------------------------------------------------- 1 holdings */

export function StepHoldings() {
  const meta = useStore((s) => s.meta)!
  const presetName = useStore((s) => s.pfPresetName)
  const applyPreset = useStore((s) => s.applyPfPreset)
  const overlayOn = useStore((s) => s.overlayOn)
  const overlayStructure = useStore((s) => s.overlay?.structure)
  const symbols = useStore((s) => s.symbols)
  const { pf, patch } = usePf()
  const color = useHoldingColors()
  const presets = meta.portfolio?.presets ?? []
  const preset = presets.find((p) => p.name === presetName)
  const matches = (p: PortfolioPreset) => presetMatches(p, pf, overlayOn, overlayStructure)
  const sum = sumWeights(pf)
  const cash = 1 - sum
  const over = sum > 1 + 1e-6
  const setH = (holdings: Holding[]) => patch({ holdings })
  const setW = (i: number, w: number) => setH(pf.holdings.map((h, j) => (j === i ? { ...h, weight: w } : h)))
  const n = pf.holdings.length

  return (
    <Stack>
      <div>
        <div className="mb-2 flex items-center justify-between gap-2">
          <div className="text-[11px] font-semibold tracking-wider text-faint uppercase">Quick start</div>
          {preset && !matches(preset) && (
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
          {presets.map((p) => (
            <Chip key={p.name} active={p.name === presetName && matches(p)} onClick={() => applyPreset(p.name)} className="snap-start">
              <span title={p.description}>{p.name}</span>
            </Chip>
          ))}
        </div>
      </div>

      <SymbolSearch
        exclude={pf.holdings.map((h) => h.symbol)}
        onPick={(s) => {
          const rest = Math.round(Math.max(0, cash) * 1000) / 1000
          setH([...pf.holdings, { symbol: s.symbol, weight: rest >= 0.005 ? rest : 0 }])
        }}
      />

      <div className="flex flex-col gap-2">
        {pf.holdings.length === 0 && (
          <p className="rounded-lg border border-dashed border-line px-3 py-3 text-center text-xs text-muted">
            No holdings: the account stays in cash{overlayOn ? ' and only the overlay trades' : ''}.
          </p>
        )}
        {pf.holdings.map((h, i) => {
          const info = symbols[h.symbol]
          return (
            <div key={h.symbol} className="rounded-lg border border-line bg-panel-2 px-3 pt-2 pb-1">
              <div className="flex items-center gap-2">
                <span className="size-2.5 shrink-0 rounded-sm" style={{ background: color(i) }} aria-hidden="true" />
                <span className="text-sm font-semibold text-fg">{h.symbol}</span>
                <span className="min-w-0 flex-1 truncate text-xs text-muted" title={info ? `${info.name ?? ''} · ${listing(info)}` : undefined}>
                  {info?.name ?? ''}
                </span>
                {info?.delisted_on && (
                  <span className="shrink-0 rounded bg-neg-soft px-1.5 py-px text-[10px] font-medium text-neg" title={`Delisted ${info.delisted_on}`}>
                    delisted
                  </span>
                )}
                <button
                  type="button"
                  onClick={() => setH(pf.holdings.filter((_, j) => j !== i))}
                  aria-label={`Remove ${h.symbol}`}
                  className="-mr-2 flex size-9 shrink-0 items-center justify-center rounded-md text-faint hover:bg-neg-soft hover:text-neg sm:size-8"
                >
                  <Icon name="close" className="size-3.5" />
                </button>
              </div>
              <div className="flex items-center gap-3">
                <input
                  type="range"
                  aria-label={`${h.symbol} weight`}
                  className="range"
                  min={0}
                  max={1}
                  step={0.01}
                  value={Math.min(h.weight, 1)}
                  style={{ ['--fill' as string]: `${Math.min(100, h.weight * 100)}%` }}
                  onChange={(e) => setW(i, Number(e.target.value))}
                />
                <NumberInput value={h.weight} onChange={(v) => setW(i, v)} spec={P('weight')} ariaLabel={`${h.symbol} weight %`} />
              </div>
            </div>
          )
        })}
        <div className="flex items-center gap-2 rounded-lg border border-line px-3 py-2">
          <span className="size-2.5 shrink-0 rounded-sm bg-[var(--bench)]" aria-hidden="true" />
          <span className="text-sm font-semibold text-fg">Cash</span>
          <span className="min-w-0 flex-1 truncate text-xs text-muted">the remainder{pf.interest_on_cash ? ', earns T-bills' : ''}</span>
          <span className={cx('text-sm tabular-nums', over ? 'text-neg' : 'text-fg')}>{num(Math.max(0, cash) * 100, 1)}%</span>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <Chip
          onClick={() => n && setH(pf.holdings.map((h) => ({ ...h, weight: Math.round((1 / n) * 1e6) / 1e6 })))}
        >
          Equal weight
        </Chip>
        <Chip
          onClick={() =>
            sum > 0 && setH(pf.holdings.map((h) => ({ ...h, weight: Math.round((h.weight / sum) * 1e6) / 1e6 })))
          }
        >
          Normalize to 100%
        </Chip>
        <span className={cx('ml-auto text-xs tabular-nums', over ? 'font-semibold text-neg' : 'text-muted')}>
          Total {num(sum * 100, 1)}%
        </span>
      </div>
      {over && (
        <Banner tone="warn">
          Weights add up to {num(sum * 100, 1)}%. They must total 100% or less (the rest is cash). To hold more than
          your equity, set leverage in step 2.
        </Banner>
      )}
    </Stack>
  )
}

/* ----------------------------------------------------------------------------------------- 2 rebalance & leverage */

function maxDate(a: string, b: string) {
  return a > b ? a : b
}

export function usePfRange(): { lo: string; hi: string; optionsStart: string } {
  const meta = useStore((s) => s.meta)!
  const ticker = useStore((s) => s.ticker)
  const lo = meta.portfolio?.defaults.start ?? '2016-01-04'
  const hi = maxDate(meta.portfolio?.defaults.end ?? meta.defaults.end, ticker?.last_date ?? '')
  return { lo, hi, optionsStart: meta.options_start }
}

function PfDateRange() {
  const { pf, patch } = usePf()
  const { lo, hi, optionsStart } = usePfRange()
  const ranges: [string, string | null][] = [
    ['5Y', maxDate(lo, addYears(hi, -5))],
    ['10Y', maxDate(lo, addYears(hi, -10))],
    ['Max', lo],
    ['Options era', optionsStart],
  ]
  return (
    <>
      <div className="flex flex-wrap gap-2">
        {ranges.map(([l, s]) => (
          <Chip key={l} active={pf.start === s && pf.end === hi} onClick={() => patch({ start: s ?? lo, end: hi })}>
            {l}
          </Chip>
        ))}
      </div>
      <div className="grid grid-cols-2 gap-2">
        <DateInput label="From" value={pf.start} min={lo} max={pf.end} onChange={(v) => patch({ start: v })} />
        <DateInput label="To" value={pf.end} min={pf.start} max={hi} onChange={(v) => patch({ end: v })} />
      </div>
    </>
  )
}

function Benchmark({ f }: OverrideProps) {
  const { pf, patch } = usePf()
  return (
    <div>
      <div className="mb-1.5 flex items-center justify-between gap-3">
        <div className="min-w-0" title={f?.help}>
          <div className="text-sm text-fg">{f?.label}</div>
          <div className="text-xs text-faint">{f?.hint}</div>
        </div>
        <span className="rounded-md bg-raised px-2 py-1 text-sm font-semibold text-fg">{pf.benchmark}</span>
      </div>
      <SymbolSearch compact label="Change benchmark" placeholder="Change benchmark…" onPick={(s) => patch({ benchmark: s.symbol })} />
    </div>
  )
}

function LeverageNote() {
  const { pf } = usePf()
  return (
    <>
      <p className="-mt-2 text-xs text-faint">
        {pf.leverage > 1.0001
          ? `Above 1.0× the extra ${fmtPf('leverage', pf.leverage - 1)} of equity is a margin loan that pays T-bill + spread.`
          : 'Above 1.0× the excess is financed by a margin loan (T-bill + spread).'}
      </p>
      {pf.margin_model === 'cash' && pf.leverage > 1.0001 && (
        <Banner>A cash account cannot borrow: switch the margin model in step 3 to use leverage.</Banner>
      )}
    </>
  )
}

function PfCostsNote() {
  const on = useStore((s) => s.overlayOn)
  return (
    <p className="text-xs text-faint">
      {on ? 'Option fees, commission and slippage are in the overlay’s Costs step (4f).' : 'Turn on the overlay for option costs.'}
    </p>
  )
}

/** The portfolio config as a generated-form binding (no nullable fields). */
function usePfBinding(): Binding {
  const { pf, patch } = usePf()
  const defaults = useStore((s) => s.meta?.portfolio?.defaults)
  return useMemo(
    () => ({
      values: pf as unknown as Record<string, unknown>,
      defaults: (defaults ?? {}) as unknown as Record<string, unknown>,
      set: (k, v) => patch({ [k]: v } as Partial<PortfolioConfig>),
      patch: (p) => patch(p as Partial<PortfolioConfig>),
      toggle: () => {},
      scope: 'portfolio' as const,
    }),
    [pf, defaults, patch],
  )
}

/* /* ----------------------------------------------------------------------------------------- 4 options overlay */

function UnderlyingInput() {
  const overlay = useStore((s) => s.overlay)!
  const patch = useStore((s) => s.patchOverlay)
  const [text, setText] = useState(overlay.ticker)
  const [state, setState] = useState<{ loading?: string; info?: TickerInfo; error?: string }>({})
  useEffect(() => setText(overlay.ticker), [overlay.ticker])
  useEffect(() => {
    let live = true
    setState({ loading: overlay.ticker })
    api
      .ticker(overlay.ticker)
      .then((info) => live && setState({ info }))
      .catch((e: Error) => live && setState({ error: e.message }))
    return () => {
      live = false
    }
  }, [overlay.ticker])
  const submit = () => {
    const t = text.trim().toUpperCase()
    if (t && t !== overlay.ticker) patch({ ticker: t })
    else setText(overlay.ticker)
  }
  return (
    <div className="flex items-center justify-between gap-3">
      <div className="min-w-0">
        <div className="text-sm text-fg">Underlying</div>
        <div className={cx('truncate text-xs', state.error ? 'text-neg' : 'text-faint')}>
          {state.loading ? (
            <span className="inline-flex items-center gap-1">
              <Spinner className="size-3 text-accent" /> Loading {state.loading}… first load takes ~15 s
            </span>
          ) : state.error ? (
            state.error
          ) : state.info ? (
            <span title={state.info.note ?? undefined} className={state.info.kind === 'index' ? 'text-warn' : ''}>
              {`${num(state.info.spot)} on ${shortDate(state.info.last_date)} · options from ${
                state.info.kind === 'index' ? shortDate(state.info.options_start) : monthYear(state.info.options_start)
              }`}
            </span>
          ) : null}
        </div>
      </div>
      <form
        onSubmit={(e) => {
          e.preventDefault()
          submit()
        }}
      >
        <input
          aria-label="Overlay underlying"
          list="optlab-index-tickers"
          value={text}
          onChange={(e) => setText(e.target.value.toUpperCase())}
          onBlur={submit}
          spellCheck={false}
          autoCapitalize="characters"
          className={cx(
            'h-10 w-24 rounded-md border bg-panel-2 px-2 text-right text-sm font-semibold tracking-wide text-fg uppercase outline-none focus:border-accent sm:h-8',
            state.error ? 'border-neg' : 'border-line',
          )}
        />
      </form>
    </div>
  )
}

/** Covered call: which holdings get calls. 'all' (the default) or a subset, as toggle chips. */
function CoveredScope() {
  const overlay = useStore((s) => s.overlay)!
  const patch = useStore((s) => s.patchOverlay)
  const pf = useStore((s) => s.pf)!
  const cover = useStore((s) => s.pfCover)
  const held = pf.holdings.filter((h) => h.weight > 0).map((h) => h.symbol)
  const scope = overlay.cc_underlyings ?? 'all'
  const all = scope === 'all'
  const picked = all ? held : scope.filter((x) => held.includes(x))
  const toggle = (sym: string) => {
    const next = picked.includes(sym) ? picked.filter((x) => x !== sym) : held.filter((x) => x === sym || picked.includes(x))
    patch({ cc_underlyings: next.length === held.length || next.length === 0 ? 'all' : next })
  }
  const small = (cover ?? []).filter((r) => r.lots < 1 && picked.includes(r.symbol))
  const missing = all ? [] : scope.filter((x) => !held.includes(x))
  return (
    <div className="flex flex-col gap-2.5">
      <div>
        <FieldLabel hint="Each holding gets its own chain, delta pick and share count">Write calls on</FieldLabel>
        <Segmented
          label="Write calls on"
          value={all ? 'all' : 'some'}
          onChange={(v) => patch({ cc_underlyings: v === 'all' ? 'all' : held.slice(0, Math.max(1, held.length - 1)) })}
          options={[
            { value: 'all', label: 'All holdings' },
            { value: 'some', label: 'Choose holdings' },
          ]}
        />
      </div>
      {held.length === 0 ? (
        <Banner>A covered call needs holdings: add some in step 1.</Banner>
      ) : (
        <div className="flex flex-wrap gap-1.5" role="group" aria-label="Holdings with covered calls">
          {held.map((sym) => (
            <Chip key={sym} active={picked.includes(sym)} onClick={() => toggle(sym)}>
              <span aria-label={`${sym} ${picked.includes(sym) ? 'on' : 'off'}`}>{sym}</span>
            </Chip>
          ))}
        </div>
      )}
      {missing.length > 0 && (
        <Banner>
          {missing.join(', ')} {missing.length === 1 ? 'is' : 'are'} no longer a holding: pick again or switch to all holdings.
        </Banner>
      )}
      {small.length > 0 && (
        <Banner>
          Under 100 shares at the starting capital, so no call until the holding grows:{' '}
          {small.map((r) => `${r.symbol} ${num(r.shares, 0)} sh`).join(', ')}.{' '}
          {overlay.cc_round_lots
            ? 'Complete round lots (Size step) buys them up to 100 when free cash allows.'
            : 'Raise the capital or the weight, or turn on Complete round lots in the Size step.'}
        </Banner>
      )}
    </div>
  )
}

/** Short put: puts on the overlay ticker, or one put book per holding; assignment and sizing split. */
function PutScope() {
  const overlay = useStore((s) => s.overlay)!
  const patch = useStore((s) => s.patchOverlay)
  const pf = useStore((s) => s.pf)!
  const held = pf.holdings.filter((h) => h.weight > 0).map((h) => h.symbol)
  const scope = overlay.put_underlyings ?? 'none'
  const multi = scope !== 'none'
  const hold = overlay.put_assigned === 'hold'
  return (
    <div className="flex flex-col gap-3">
      <div>
        <FieldLabel hint="Each holding gets its own chain, delta pick and size">Sell puts on</FieldLabel>
        <Segmented
          label="Sell puts on"
          value={multi ? 'holdings' : 'ticker'}
          onChange={(v) =>
            patch(v === 'holdings' ? { put_underlyings: 'all' } : { put_underlyings: 'none', put_buy_holdings: true })
          }
          options={[
            { value: 'ticker', label: 'One ticker' },
            { value: 'holdings', label: 'Every holding' },
          ]}
        />
      </div>
      {multi && held.length === 0 && <Banner>Puts on the holdings need holdings: add some in step 1.</Banner>}
      <ToggleRow
        label="Take assignment"
        hint="ITM at expiry: 100 shares per contract bought at the strike and held (holds to expiry)"
        checked={hold}
        onChange={(v) => patch(v ? { put_assigned: 'hold', exit_sessions_before_expiry: 0 } : { put_assigned: 'cash' })}
      />
      {multi && (
        <>
          <ToggleRow
            label="Start in cash"
            hint="Holdings only name the put universe: no stock bought up front, never rebalanced"
            checked={!(overlay.put_buy_holdings ?? true)}
            onChange={(v) => patch({ put_buy_holdings: !v })}
          />
          <div>
            <FieldLabel hint="How bp_pct is shared across the holdings" info={META.options.bp_split?.help}>
              {META.options.bp_split?.label ?? 'Split buying power'}
            </FieldLabel>
            <Segmented
              label="Split buying power"
              value={overlay.bp_split ?? 'none'}
              onChange={(v) => patch({ bp_split: v })}
              options={(META.options.bp_split?.choices ?? []).map((c) => ({
                value: c.value as typeof overlay.bp_split,
                label: c.label,
              }))}
            />
          </div>
        </>
      )}
      {hold && !multi && !held.includes(overlay.ticker) && (
        <Banner>Assigned shares go into a holding: add {overlay.ticker} to the holdings or sell puts on every holding.</Banner>
      )}
      {!(overlay.put_buy_holdings ?? true) && multi && pf.rebalance !== 'none' && (
        <Banner>Starting in cash ignores the rebalance schedule: assigned shares are held.</Banner>
      )}
    </div>
  )
}

export function StepOverlay() {
  const on = useStore((s) => s.overlayOn)
  const setOn = useStore((s) => s.setOverlayOn)
  const pf = useStore((s) => s.pf)!
  const meta = useStore((s) => s.meta)!
  const ov = useStore((s) => s.overlay)
  const covered = !!meta.structures.find((s) => s.name === ov?.structure)?.portfolio_only
  return (
    <Stack>
      <ToggleRow label="Sell options against the shares" checked={on} onChange={setOn} />
      <p className="-mt-2 text-xs leading-relaxed text-faint">
        Same margin account: sizing uses the margin excess the shares leave. The overlay only trades from{' '}
        {monthYear(meta.options_start)}, when option data starts.
      </p>
      {on && (
        <div className="fade-in flex flex-col gap-4">
          {pf.margin_model === 'cash' && (
            <Banner>
              A cash account allows no naked options: only cash-secured puts, defined-risk spreads and covered calls
              trade.
            </Banner>
          )}
          {pf.end < meta.options_start && (
            <Banner>The backtest ends before option data starts, so the overlay never trades.</Banner>
          )}
          {!covered && ov?.structure === 'Short put' && <PutScope />}
          {covered ? <CoveredScope /> : (ov?.put_underlyings ?? 'none') !== 'none' && ov?.structure === 'Short put' ? null : <UnderlyingInput />}
          <div className="rounded-lg border border-line p-3">
            <OverlayCfg>
              <OptionsTabs nested />
            </OverlayCfg>
          </div>
        </div>
      )}
    </Stack>
  )
}

/* ----------------------------------------------------------------------------------------- generated steps */

/** Bespoke parts of the portfolio builder, by name (optlab/fieldmeta.py PF_GROUPS); the rest renders from metadata. */
const PF_OVERRIDES: Overrides = {
  holdings: StepHoldings,
  pf_date_range: PfDateRange,
  benchmark: Benchmark,
  '@leverage_note': LeverageNote,
  '@overlay': StepOverlay,
  '@pf_costs_note': PfCostsNote,
}

function PfStep({ id }: { id: string }) {
  const b = usePfBinding()
  const g = META.pf_groups.find((x) => x.id === id)
  if (!g) return null
  return <SchemaGroup g={g} fields={META.portfolio} b={b} overrides={PF_OVERRIDES} />
}

const pfStepCache = new Map<string, StepDef>()

/** The portfolio builder steps, from the field metadata. */
export function pfSteps(): StepDef[] {
  return META.pf_groups.map((g) => {
    let s = pfStepCache.get(g.id)
    if (!s) {
      const C = () => <PfStep id={g.id} />
      C.displayName = `PfStep_${g.id}`
      s = { id: g.id, title: g.title, short: g.short, C }
      pfStepCache.set(g.id, s)
    }
    return s
  })
}

function usePfDirty(): (id: string) => boolean {
  const b = usePfBinding()
  const on = useStore((s) => s.overlayOn)
  return (id) => {
    if (id === 'overlay') return on
    const g = META.pf_groups.find((x) => x.id === id)
    return !!g && changedKeys(g, META.portfolio, b).length > 0
  }
}

/* ----------------------------------------------------------------------------------------- steps and summaries */

function usePfSummary(): (id: string) => string {
  const pf = useStore((s) => s.pf)!
  const overlay = useStore((s) => s.overlay)
  const on = useStore((s) => s.overlayOn)
  const meta = useStore((s) => s.meta)!
  return useMemo(() => {
    return (id: string) => {
      switch (id) {
        case 'holdings': {
          const cash = 1 - sumWeights(pf)
          return `${holdingsString(pf, 3)}${cash > 0.0005 && pf.holdings.length ? ` · cash ${num(cash * 100, 0)}` : ''}`
        }
        case 'rebalance':
          return [
            pf.rebalance === 'drift' ? `drift ${fmtPf('drift_pct', pf.drift_pct)}` : REBALANCE_LABEL[pf.rebalance],
            fmtPf('leverage', pf.leverage),
            `${monthYear(pf.start)} → ${monthYear(pf.end)}`,
            kmoney(pf.capital),
          ].join(' · ')
        case 'margin':
          return [
            MARGIN_LABEL[pf.margin_model],
            `+${fmtPf('margin_spread', pf.margin_spread)} loan`,
            pf.interest_on_cash ? 'cash interest' : null,
            pf.dividends === 'cash' ? 'divs → cash' : pf.dividends === 'money_market' ? 'divs → MM' : null,
            pf.margin_call === 'flag' ? 'flag calls' : null,
          ]
            .filter(Boolean)
            .join(' · ')
        case 'overlay': {
          if (!on || !overlay) return 'off'
          const st = meta.structures.find((s) => s.name === overlay.structure)
          if (st?.portfolio_only) {
            const u = overlay.cc_underlyings ?? 'all'
            return `Covered calls on ${u === 'all' ? 'all holdings' : u.join(', ')} · ${stepSummary('strikes', overlay, st, 'overlay').split(' · ').slice(0, 1).join('')}`
          }
          const pu = overlay.put_underlyings ?? 'none'
          if (overlay.structure === 'Short put' && pu !== 'none') {
            return `Short puts on ${pu === 'all' ? 'all holdings' : pu.join(', ')}${overlay.put_assigned === 'hold' ? ', held' : ''} · ${stepSummary('strikes', overlay, st, 'overlay').split(' · ').slice(0, 1).join('')}`
          }
          return `${overlay.ticker} ${overlay.structure} · ${stepSummary('strikes', overlay, st, 'overlay').split(' · ').slice(0, 1).join('')}`
        }
        case 'costs':
          return `${fmtPf('cost_bps', pf.cost_bps)} per stock trade`
      }
      return ''
    }
  }, [pf, overlay, on, meta])
}

export function PfAccordion() {
  const summary = usePfSummary()
  const dirty = usePfDirty()
  return (
    <BuilderAccordion steps={pfSteps()} summary={summary} dirty={dirty} storageKey="optlab.pfOpenSteps" defaultOpen={['holdings']} />
  )
}

export function PfTabs() {
  const summary = usePfSummary()
  const dirty = usePfDirty()
  return <BuilderTabs steps={pfSteps()} summary={summary} dirty={dirty} />
}
