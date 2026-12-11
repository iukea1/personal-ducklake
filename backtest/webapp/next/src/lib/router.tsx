import { useEffect, useState, type AnchorHTMLAttributes, type MouseEvent, type ReactNode } from 'react'

/** A tiny client router over the History API. Every app path lives under BASE (/next). */
export const BASE = '/next'

function current(): { path: string; search: URLSearchParams } {
  let p = window.location.pathname
  if (p.startsWith(BASE)) p = p.slice(BASE.length)
  if (!p.startsWith('/')) p = '/' + p
  if (p.length > 1 && p.endsWith('/')) p = p.slice(0, -1)
  return { path: p, search: new URLSearchParams(window.location.search) }
}

const listeners = new Set<() => void>()

export function navigate(to: string, opts: { replace?: boolean; keepScroll?: boolean } = {}) {
  const url = BASE + (to.startsWith('/') ? to : '/' + to)
  if (opts.replace) window.history.replaceState(null, '', url)
  else window.history.pushState(null, '', url)
  listeners.forEach((fn) => fn())
  if (!opts.keepScroll) window.scrollTo({ top: 0 })
}

export function useRoute() {
  const [r, setR] = useState(current)
  useEffect(() => {
    const fn = () => setR(current())
    listeners.add(fn)
    window.addEventListener('popstate', fn)
    return () => {
      listeners.delete(fn)
      window.removeEventListener('popstate', fn)
    }
  }, [])
  return r
}

/** Set one query parameter without a new history entry. */
export function setQuery(key: string, value: string | null) {
  const { path, search } = current()
  if (value === null) search.delete(key)
  else search.set(key, value)
  const q = search.toString()
  navigate(path + (q ? `?${q}` : ''), { replace: true, keepScroll: true })
}

export function Link({
  to,
  children,
  ...rest
}: { to: string; children: ReactNode } & Omit<AnchorHTMLAttributes<HTMLAnchorElement>, 'href'>) {
  const onClick = (e: MouseEvent<HTMLAnchorElement>) => {
    rest.onClick?.(e)
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return
    e.preventDefault()
    navigate(to)
  }
  return (
    <a {...rest} href={BASE + to} onClick={onClick}>
      {children}
    </a>
  )
}
