import { useEffect, useRef, useState, type ReactNode } from 'react'
import { cx } from '../ui'

const KEY = 'optlab.builderWidth'
const MIN = 360
const MAX = 760

/** Wider by default on wide screens: ~34% of the window, 420-520px. */
function defaultWidth() {
  return Math.round(Math.min(520, Math.max(420, window.innerWidth * 0.34)))
}

function load(): number {
  try {
    const v = Number(localStorage.getItem(KEY))
    if (v >= MIN && v <= MAX) return v
  } catch {
    /* ignore */
  }
  return defaultWidth()
}

/**
 * The desktop builder column: resizable by dragging its right edge (double-click resets; arrow keys on the handle
 * nudge it). The width is remembered per browser.
 */
export function BuilderAside({ children, className }: { children: ReactNode; className?: string }) {
  const [width, setWidth] = useState(load)
  const [drag, setDrag] = useState(false)
  const start = useRef<{ x: number; w: number } | null>(null)

  const save = (w: number | null) => {
    try {
      if (w === null) localStorage.removeItem(KEY)
      else localStorage.setItem(KEY, String(w))
    } catch {
      /* ignore */
    }
  }
  // keep at least 560px for the results
  const clamp = (w: number) => {
    const hi = Math.max(MIN, Math.min(MAX, window.innerWidth - 560))
    return Math.min(hi, Math.max(MIN, Math.round(w)))
  }

  useEffect(() => {
    if (!drag) return
    const move = (e: PointerEvent) => {
      if (start.current) setWidth(clamp(start.current.w + e.clientX - start.current.x))
    }
    const up = () => {
      setDrag(false)
      setWidth((w) => {
        save(w)
        return w
      })
    }
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', up)
    document.body.style.cursor = 'col-resize'
    document.body.style.userSelect = 'none'
    return () => {
      window.removeEventListener('pointermove', move)
      window.removeEventListener('pointerup', up)
      document.body.style.cursor = ''
      document.body.style.userSelect = ''
    }
  }, [drag])

  return (
    <aside
      style={{ width }}
      className={cx('relative hidden shrink-0 flex-col border-r border-line bg-panel lg:flex', className)}
    >
      {children}
      <div
        role="separator"
        aria-orientation="vertical"
        aria-label="Resize the builder"
        aria-valuemin={MIN}
        aria-valuemax={MAX}
        aria-valuenow={width}
        tabIndex={0}
        title="Drag to resize · double-click to reset"
        onPointerDown={(e) => {
          e.preventDefault()
          start.current = { x: e.clientX, w: width }
          setDrag(true)
        }}
        onDoubleClick={() => {
          setWidth(defaultWidth())
          save(null)
        }}
        onKeyDown={(e) => {
          const d = e.key === 'ArrowLeft' ? -24 : e.key === 'ArrowRight' ? 24 : 0
          if (!d) return
          e.preventDefault()
          const w = clamp(width + d)
          setWidth(w)
          save(w)
        }}
        className={cx(
          'group absolute top-0 -right-1.5 z-20 h-full w-3 cursor-col-resize outline-none',
          'after:absolute after:inset-y-0 after:left-1/2 after:w-0.5 after:-translate-x-1/2 after:transition-colors',
          drag ? 'after:bg-accent' : 'hover:after:bg-accent/60 focus-visible:after:bg-accent',
        )}
      />
    </aside>
  )
}
