import { useEffect, useState } from 'react'
import { api } from '../../api'
import { useStore } from '../../store'
import { useTweak } from '../../tweakStore'
import { isPf } from '../../lib/portfolio'
import { relTime } from '../../lib/format'
import type { Strategy } from '../../lib/strategiesApi'
import type { Config, Mode, PfRequest } from '../../types'
import { Banner, cx, Icon, Spinner } from '../ui'

const RECENT = 6

/** Apply a saved strategy's config to the builder of its mode. */
export async function applyStrategy(s: Strategy) {
  const st = useStore.getState()
  if (s.kind === 'portfolio') {
    const c = s.config as PfRequest
    await st.applyDraft('portfolio', c.options, c.portfolio)
  } else await st.applyDraft('options', s.config as Config, null)
  useTweak.getState().setStartedFrom(s.kind, { type: 'strategy', id: s.id, name: s.name })
}

/** "Start from": presets (read-only), saved strategies (rename, delete) and recent runs of this mode. */
export function StartFrom({ mode, onDone }: { mode: Mode; onDone: () => void }) {
  const meta = useStore((s) => s.meta)!
  const runs = useStore((s) => s.runs)
  const applyPreset = useStore((s) => s.applyPreset)
  const applyPfPreset = useStore((s) => s.applyPfPreset)
  const strategies = useTweak((s) => s.strategies)
  const loaded = useTweak((s) => s.strategiesLoaded)
  const loadErr = useTweak((s) => s.strategiesError)
  const fetchStrategies = useTweak((s) => s.fetchStrategies)
  const setStartedFrom = useTweak((s) => s.setStartedFrom)
  const [busy, setBusy] = useState<string | null>(null)
  const [err, setErr] = useState<string | null>(null)

  useEffect(() => {
    void fetchStrategies()
  }, [fetchStrategies])

  const presets =
    mode === 'portfolio'
      ? (meta.portfolio?.presets ?? []).map((p) => ({ name: p.name, description: p.description }))
      : meta.presets.map((p) => ({ name: p.name, description: p.description }))
  const mine = strategies.filter((s) => s.kind === mode)
  const recent = runs.filter((r) => (r.kind ?? 'options') === mode).slice(0, RECENT)

  const pickPreset = (name: string) => {
    if (mode === 'portfolio') applyPfPreset(name)
    else applyPreset(name)
    setStartedFrom(mode, { type: 'preset', id: name, name })
    onDone()
  }
  const pickRun = async (id: string, label: string) => {
    setBusy(id)
    setErr(null)
    try {
      const r = await api.run(id)
      const st = useStore.getState()
      if (isPf(r)) await st.applyDraft('portfolio', r.config.options, r.config.portfolio)
      else await st.applyDraft('options', r.config, null)
      setStartedFrom(mode, { type: 'run', id, name: label })
      onDone()
    } catch (e) {
      setErr((e as Error).message)
    } finally {
      setBusy(null)
    }
  }

  return (
    <div className="flex flex-col gap-3 text-sm">
      {err && <Banner tone="error">{err}</Banner>}
      <Group title="Saved strategies">
        {!loaded && <Spinner className="size-3.5 text-faint" />}
        {loadErr && <Banner tone="error">{loadErr}</Banner>}
        {loaded && !loadErr && mine.length === 0 && (
          <p className="px-1 text-xs text-faint">None yet. Use “Save” to keep the builder’s settings as a strategy.</p>
        )}
        {mine.map((s) => (
          <StrategyRow key={s.id} s={s} onUse={async () => {
            setBusy(s.id)
            try {
              await applyStrategy(s)
              onDone()
            } finally {
              setBusy(null)
            }
          }} busy={busy === s.id} />
        ))}
      </Group>
      <Group title="Presets">
        {presets.map((p) => (
          <PickRow key={p.name} title={p.name} sub={p.description} badge="preset" onClick={() => pickPreset(p.name)} />
        ))}
      </Group>
      {recent.length > 0 && (
        <Group title="Recent runs">
          {recent.map((r) => (
            <PickRow
              key={r.id}
              title={r.label}
              sub={relTime(r.created_at)}
              busy={busy === r.id}
              onClick={() => void pickRun(r.id, r.label)}
            />
          ))}
        </Group>
      )}
    </div>
  )
}

function Group({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div>
      <div className="mb-1 px-1 text-[11px] font-medium tracking-wide text-faint uppercase">{title}</div>
      <div className="flex flex-col gap-0.5">{children}</div>
    </div>
  )
}

function PickRow({ title, sub, badge, onClick, busy }: { title: string; sub?: string; badge?: string; onClick: () => void; busy?: boolean }) {
  return (
    <button type="button" onClick={onClick} disabled={busy} className="flex min-h-10 w-full items-start gap-2 rounded-md px-2 py-1.5 text-left hover:bg-panel-2 disabled:opacity-60">
      <span className="min-w-0 flex-1">
        <span className="block truncate text-[13px] text-fg">{title}</span>
        {sub && <span className="line-clamp-1 text-[11px] text-faint">{sub}</span>}
      </span>
      {badge && <span className="mt-0.5 shrink-0 rounded bg-raised px-1.5 py-px text-[10px] text-muted uppercase">{badge}</span>}
      {busy && <Spinner className="mt-0.5 size-3.5 text-faint" />}
    </button>
  )
}

function StrategyRow({ s, onUse, busy }: { s: Strategy; onUse: () => void; busy: boolean }) {
  const updateStrategy = useTweak((t) => t.updateStrategy)
  const deleteStrategy = useTweak((t) => t.deleteStrategy)
  const [editing, setEditing] = useState(false)
  const [name, setName] = useState(s.name)
  const [confirm, setConfirm] = useState(false)
  const [err, setErr] = useState<string | null>(null)

  const rename = async () => {
    const n = name.trim()
    if (!n || n === s.name) return setEditing(false)
    try {
      await updateStrategy(s.id, { name: n })
      setEditing(false)
      setErr(null)
    } catch (e) {
      setErr((e as Error).message)
    }
  }

  return (
    <div className="rounded-md hover:bg-panel-2">
      <div className="flex items-start gap-1">
        {editing ? (
          <form
            className="flex min-w-0 flex-1 items-center gap-1 p-1"
            onSubmit={(e) => {
              e.preventDefault()
              void rename()
            }}
          >
            <input
              autoFocus
              value={name}
              maxLength={80}
              onChange={(e) => setName(e.target.value)}
              onKeyDown={(e) => e.key === 'Escape' && (setEditing(false), setName(s.name))}
              aria-label="Strategy name"
              className="h-8 min-w-0 flex-1 rounded-md border border-line bg-panel-2 px-2 text-[13px] text-fg outline-none focus:border-accent"
            />
            <button type="submit" className="min-h-8 rounded-md px-2 text-xs font-medium text-accent hover:bg-accent-soft">Save</button>
          </form>
        ) : (
          <button type="button" onClick={onUse} disabled={busy} className="flex min-h-10 min-w-0 flex-1 flex-col px-2 py-1.5 text-left disabled:opacity-60">
            <span className="block w-full truncate text-[13px] text-fg">{s.name}</span>
            <span className="line-clamp-1 text-[11px] text-faint">{s.description || `saved ${relTime(s.updated_at)}`}</span>
          </button>
        )}
        {!editing && (
          <>
            <button
              type="button"
              onClick={() => setEditing(true)}
              aria-label={`Rename ${s.name}`}
              title="Rename"
              className="flex size-9 shrink-0 items-center justify-center rounded-md text-faint hover:bg-raised hover:text-fg"
            >
              <svg viewBox="0 0 24 24" className="size-3.5" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <path d="M4 20h4L19 9l-4-4L4 16zM13.5 6.5l4 4" />
              </svg>
            </button>
            {confirm ? (
              <button
                type="button"
                autoFocus
                onBlur={() => setConfirm(false)}
                onClick={async () => {
                  try {
                    await deleteStrategy(s.id)
                  } catch (e) {
                    setErr((e as Error).message)
                  }
                  setConfirm(false)
                }}
                className="min-h-9 shrink-0 rounded-md bg-neg-soft px-2 text-xs font-medium text-neg"
              >
                Delete?
              </button>
            ) : (
              <button
                type="button"
                onClick={() => setConfirm(true)}
                aria-label={`Delete ${s.name}`}
                title="Delete"
                className={cx('flex size-9 shrink-0 items-center justify-center rounded-md text-faint hover:bg-neg-soft hover:text-neg')}
              >
                <Icon name="trash" className="size-3.5" />
              </button>
            )}
          </>
        )}
      </div>
      {err && <p className="px-2 pb-1 text-xs text-neg">{err}</p>}
    </div>
  )
}
