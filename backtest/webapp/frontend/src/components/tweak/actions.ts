import { useStore } from '../../store'
import { useTweak } from '../../tweakStore'
import { makeValues, MAX_VALUES } from '../results/SweepTab'
import { FIELDS } from '../../lib/fields'
import { PF_FIELDS } from '../../lib/portfolio'
import type { Config, ConfigKey, Mode, PfKey, PfRequest } from '../../types'
import { rangeAround, suggestedRange, type DiffItem } from './diff'

function isIntParam(param: string): boolean {
  const [scope, f] = param.includes('.') ? param.split('.') : ['options', param]
  return scope === 'portfolio' ? !!PF_FIELDS[f as PfKey]?.int : !!FIELDS[f as ConfigKey]?.int
}

/** Sweep `param` around `value` (the suggested range when null) and open the Sweep tab with the result. */
export function sweepAround(mode: Mode, param: string, value: number | null, useDraft: boolean) {
  const meta = useStore.getState().meta
  if (!meta) return
  const r = suggestedRange(meta, param)
  if (!r) return
  let range = rangeAround(r, value)
  let values = makeValues(range[0], range[1], range[2], isIntParam(param))
  if (values.length > MAX_VALUES) {
    range = r
    values = makeValues(r[0], r[1], r[2], isIntParam(param)).slice(0, MAX_VALUES)
  }
  if (!values.length) return
  void useTweak.getState().sweep(mode, param, range, values, useDraft)
  // bring the results (where the Sweep tab lives) into view
  setTimeout(() => document.querySelector('[role="tablist"][aria-label="Results"]')?.scrollIntoView({ behavior: 'smooth', block: 'start' }), 50)
}

/** Put one changed field back to the baseline's value. */
export function revertItem(mode: Mode, base: Config | PfRequest, it: DiffItem) {
  const st = useStore.getState()
  if (mode === 'options') {
    const b = base as Config
    if (it.field === 'ticker') {
      void st.loadTicker(b.ticker)
      return
    }
    st.patch({ [it.field]: b[it.field as ConfigKey] } as Partial<Config>)
    return
  }
  const b = base as PfRequest
  if (it.scope === 'portfolio') {
    const v = b.portfolio[it.field as PfKey]
    st.patchPf({ [it.field]: it.field === 'holdings' ? (v as PfRequest['portfolio']['holdings']).map((h) => ({ ...h })) : v })
  } else if (it.scope === 'overlay_on') {
    if (b.options) st.patchOverlay(b.options)
    st.setOverlayOn(!!b.options)
  } else if (it.scope === 'overlay' && b.options) {
    st.patchOverlay({ [it.field]: b.options[it.field as ConfigKey] } as Partial<Config>)
  }
}

/** Put every field back to the baseline's config. */
export function revertAll(mode: Mode, base: Config | PfRequest) {
  const st = useStore.getState()
  if (mode === 'options') void st.applyDraft('options', base as Config, null)
  else {
    const b = base as PfRequest
    void st.applyDraft('portfolio', b.options, b.portfolio)
  }
}
