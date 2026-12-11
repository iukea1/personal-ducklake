import { StrictMode, useEffect } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import { Shell } from './components/Shell'
import { ButtonLink } from './components/ui'
import { setQuery, useRoute } from './lib/router'
import { AdvancedPage } from './pages/Advanced'
import { AppHome } from './pages/AppHome'
import { BuilderPage } from './pages/Builder'
import { Demo } from './pages/Demo'
import { Landing } from './pages/Landing'
import { RunView, isLens } from './pages/RunView'
import { RunsPage } from './pages/Runs'

const TITLES: [RegExp, string][] = [
  [/^\/$/, 'Optlab: know before you trade'],
  [/^\/demo/, 'Tour · Optlab'],
  [/^\/app\/build/, 'Build a plan · Optlab'],
  [/^\/app\/advanced/, 'Advanced builder · Optlab'],
  [/^\/app\/runs/, 'Runs · Optlab'],
  [/^\/app\/run\//, 'Run · Optlab'],
  [/^\/app/, 'Goals · Optlab'],
]

function App() {
  const { path, search } = useRoute()
  useEffect(() => {
    document.title = TITLES.find(([re]) => re.test(path))?.[1] ?? 'Optlab'
  }, [path])
  const runMatch = path.match(/^\/app\/run\/([^/]+)$/)
  let page
  if (path === '/') page = <Landing />
  else if (path === '/demo') page = <Demo step={Number(search.get('step') ?? 0) || 0} />
  else if (path === '/app') page = <AppHome />
  else if (path === '/app/build') page = <BuilderPage goalId={search.get('goal')} />
  else if (path === '/app/advanced') page = <AdvancedPage key={search.get('from') ?? ''} fromId={search.get('from')} />
  else if (path === '/app/runs') page = <RunsPage />
  else if (runMatch) {
    const lens = search.get('lens')
    const t = search.get('trade')
    page = (
      <RunView
        key={runMatch[1]}
        id={decodeURIComponent(runMatch[1])}
        lens={isLens(lens) ? lens : 'answer'}
        onLens={(l) => setQuery('lens', l)}
        trade={t ? Number(t) : null}
        onTrade={(n) => setQuery('trade', String(n))}
      />
    )
  } else
    page = (
      <div className="py-16 text-center">
        <h1 className="text-3xl font-bold">Page not found</h1>
        <p className="mt-2 text-muted">There is nothing at this address.</p>
        <div className="mt-6">
          <ButtonLink to="/">Go to the start</ButtonLink>
        </div>
      </div>
    )
  return <Shell path={path}>{page}</Shell>
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
)
