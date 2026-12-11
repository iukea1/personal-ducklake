import { createContext, useContext, useMemo, type ReactNode } from 'react'
import { useStore } from '../../store'
import type { Config, ConfigKey } from '../../types'

/**
 * The options config the builder steps edit. Options mode edits the main config; Portfolio mode wraps the same
 * steps in an OverlayCfg provider so they edit the overlay config instead.
 */
export interface CfgApi {
  /** "overlay": the steps hide what the portfolio owns (range, capital, margin model, margin call, cash interest) */
  scope: 'options' | 'overlay'
  c: Config
  set: <K extends ConfigKey>(k: K, v: Config[K]) => void
  patch: (p: Partial<Config>) => void
  opt: (k: ConfigKey, on: boolean) => void
  presetName: string | null
  applyPreset: (name: string) => void
}

const Ctx = createContext<CfgApi | null>(null)

function useMainCfg(): CfgApi {
  const c = useStore((s) => s.config)
  const set = useStore((s) => s.setField)
  const patch = useStore((s) => s.patch)
  const opt = useStore((s) => s.toggleOptional)
  const presetName = useStore((s) => s.presetName)
  const applyPreset = useStore((s) => s.applyPreset)
  return useMemo(
    () => ({ scope: 'options' as const, c: c!, set, patch, opt, presetName, applyPreset }),
    [c, set, patch, opt, presetName, applyPreset],
  )
}

export function useCfg(): CfgApi {
  const ctx = useContext(Ctx)
  const main = useMainCfg()
  return ctx ?? main
}

export function OverlayCfg({ children }: { children: ReactNode }) {
  const c = useStore((s) => s.overlay)
  const set = useStore((s) => s.setOverlayField)
  const patch = useStore((s) => s.patchOverlay)
  const opt = useStore((s) => s.toggleOverlayOptional)
  const presetName = useStore((s) => s.overlayPresetName)
  const applyPreset = useStore((s) => s.applyOverlayPreset)
  const value = useMemo(
    () => (c ? { scope: 'overlay' as const, c, set, patch, opt, presetName, applyPreset } : null),
    [c, set, patch, opt, presetName, applyPreset],
  )
  if (!value) return null
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>
}
