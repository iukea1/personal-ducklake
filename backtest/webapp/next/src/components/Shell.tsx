import type { ReactNode } from 'react'
import { Link } from '../lib/router'

const NAV = [
  { to: '/demo', label: 'Demo' },
  { to: '/app', label: 'App' },
  { to: '/app/runs', label: 'Runs' },
]

export function Shell({ path, children, wide = false }: { path: string; children: ReactNode; wide?: boolean }) {
  const active = (to: string) => (to === '/app' ? path === '/app' || path.startsWith('/app/build') || path.startsWith('/app/advanced') : path.startsWith(to))
  return (
    <div className="flex min-h-screen flex-col bg-white">
      <a href="#main" className="sr-only focus:not-sr-only focus:absolute focus:left-2 focus:top-2 focus:z-50 focus:rounded focus:bg-white focus:px-3 focus:py-2">
        Skip to content
      </a>
      <header className="border-b border-rule bg-white">
        <div className={`mx-auto flex items-center gap-2 px-4 py-1.5 ${wide ? 'max-w-7xl' : 'max-w-6xl'}`}>
          <Link to="/" className="mr-auto inline-flex min-h-11 items-center gap-2 text-lg font-bold tracking-tight text-ink no-underline">
            <Mark />
            Optlab
          </Link>
          <nav aria-label="Main" className="flex items-center gap-0.5 sm:gap-1">
            {NAV.map((n) => (
              <Link
                key={n.to}
                to={n.to}
                aria-current={active(n.to) ? 'page' : undefined}
                className={`inline-flex min-h-11 items-center rounded-lg px-2.5 text-[15px] font-semibold no-underline sm:px-3 ${
                  active(n.to) ? 'bg-accent-soft text-accent-ink' : 'text-ink hover:bg-soft'
                }`}
              >
                {n.label}
              </Link>
            ))}
            <Link
              to="/app/build"
              className="ml-1 hidden min-h-11 items-center rounded-lg bg-accent px-3 text-[15px] font-semibold text-white no-underline hover:bg-accent-ink sm:inline-flex"
            >
              Build a plan
            </Link>
          </nav>
        </div>
      </header>
      <main id="main" className={`mx-auto w-full flex-1 px-4 py-6 sm:py-8 ${wide ? 'max-w-7xl' : 'max-w-6xl'}`}>
        {children}
      </main>
      <footer className="border-t border-rule bg-soft">
        <div className="mx-auto flex max-w-6xl flex-col gap-2 px-4 py-6 text-sm text-muted sm:flex-row sm:items-center sm:justify-between">
          <p className="font-semibold text-ink">Hypothetical backtests on past prices. Not investment advice.</p>
          <p>
            Optlab simulates trades on recorded market data; real fills, taxes and future markets will differ.{' '}
            <a href="/" className="inline-block py-2 text-accent-ink underline underline-offset-2">
              Classic Optlab
            </a>
          </p>
        </div>
      </footer>
    </div>
  )
}

function Mark() {
  return (
    <svg width="26" height="26" viewBox="0 0 26 26" aria-hidden>
      <rect x="1" y="1" width="24" height="24" rx="6" fill="#0b1f3a" />
      <path d="M6 17 L11 12 L14 15 L20 8" stroke="#ffffff" strokeWidth="2.2" fill="none" strokeLinecap="round" strokeLinejoin="round" />
      <circle cx="20" cy="8" r="1.8" fill="#4f55f1" />
    </svg>
  )
}
