import { useState } from 'react'
import { useStore } from '../../store'
import { useTweak } from '../../tweakStore'
import { diffConfig } from '../../lib/fields'
import { diffPf, isPf, pfRequest } from '../../lib/portfolio'
import type { Config, Mode, PfRequest } from '../../types'
import { Banner, Button, Spinner } from '../ui'

/** The builder's current settings in the shape a strategy stores. */
function draftConfig(mode: Mode): Config | PfRequest | null {
  const s = useStore.getState()
  if (mode === 'portfolio') return s.pf ? pfRequest(s.pf, s.overlay, s.overlayOn) : null
  return s.config
}

/** The run on screen when the builder still matches it (saved as the strategy's source run). */
function matchingRun(mode: Mode, cfg: Config | PfRequest): string | null {
  const s = useStore.getState()
  if (mode === 'portfolio') {
    const r = s.pfRun
    return r && isPf(r) && diffPf(r.config, cfg as PfRequest).length === 0 ? r.id : null
  }
  const r = s.run
  return r && diffConfig(r.config, cfg as Config).length === 0 ? r.id : null
}

/** "Save as strategy" (name + description); "Update" when the builder started from a saved strategy. */
export function SaveStrategy({ mode, onDone }: { mode: Mode; onDone: () => void }) {
  const from = useTweak((s) => s.startedFrom[mode])
  const createStrategy = useTweak((s) => s.createStrategy)
  const updateStrategy = useTweak((s) => s.updateStrategy)
  const ownStrategy = from?.type === 'strategy' ? from : null
  const [name, setName] = useState(from?.type === 'preset' ? `${from.name} (my version)` : '')
  const [desc, setDesc] = useState('')
  const [busy, setBusy] = useState<'new' | 'update' | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [done, setDone] = useState<string | null>(null)

  const saveNew = async () => {
    const cfg = draftConfig(mode)
    if (!cfg || !name.trim()) return
    setBusy('new')
    setErr(null)
    try {
      const s = await createStrategy({ name: name.trim(), description: desc.trim(), kind: mode, config: cfg, source_run: matchingRun(mode, cfg) })
      setDone(`Saved “${s.name}”.`)
      setTimeout(onDone, 900)
    } catch (e) {
      setErr((e as Error).message)
    } finally {
      setBusy(null)
    }
  }

  const update = async () => {
    const cfg = draftConfig(mode)
    if (!cfg || !ownStrategy) return
    setBusy('update')
    setErr(null)
    try {
      const s = await updateStrategy(ownStrategy.id, { config: cfg, ...(desc.trim() ? { description: desc.trim() } : {}) })
      setDone(`Updated “${s.name}”.`)
      setTimeout(onDone, 900)
    } catch (e) {
      setErr((e as Error).message)
    } finally {
      setBusy(null)
    }
  }

  return (
    <form
      className="flex flex-col gap-2"
      onSubmit={(e) => {
        e.preventDefault()
        void saveNew()
      }}
    >
      {ownStrategy && (
        <div className="flex items-center gap-2 rounded-lg border border-line bg-panel-2 px-2.5 py-2 text-xs text-muted">
          <span className="min-w-0 flex-1 truncate">
            Started from <span className="text-fg">{ownStrategy.name}</span>
          </span>
          <Button className="shrink-0" onClick={() => void update()} disabled={!!busy}>
            {busy === 'update' && <Spinner className="size-3.5" />} Update it
          </Button>
        </div>
      )}
      {from?.type === 'preset' && (
        <p className="text-xs text-faint">Presets are read-only: this saves a new strategy.</p>
      )}
      <label className="block">
        <span className="mb-1 block text-xs text-faint">{ownStrategy ? 'Or save as a new strategy' : 'Name'}</span>
        <input
          autoFocus
          value={name}
          maxLength={80}
          onChange={(e) => setName(e.target.value)}
          placeholder="e.g. SPY 30Δ put, 70% TP"
          aria-label="Strategy name"
          className="h-9 w-full rounded-md border border-line bg-panel-2 px-2.5 text-sm text-fg outline-none placeholder:text-faint focus:border-accent"
        />
      </label>
      <label className="block">
        <span className="mb-1 block text-xs text-faint">Description (optional)</span>
        <textarea
          value={desc}
          maxLength={1000}
          rows={2}
          onChange={(e) => setDesc(e.target.value)}
          aria-label="Strategy description"
          className="w-full resize-y rounded-md border border-line bg-panel-2 px-2.5 py-1.5 text-sm text-fg outline-none focus:border-accent"
        />
      </label>
      {err && <Banner tone="error">{err}</Banner>}
      {done && <Banner tone="info">{done}</Banner>}
      <div className="flex justify-end gap-2">
        <Button variant="ghost" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" variant="primary" disabled={!name.trim() || !!busy}>
          {busy === 'new' && <Spinner className="size-3.5" />} Save as strategy
        </Button>
      </div>
    </form>
  )
}
