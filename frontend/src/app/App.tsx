import { type ReactNode, useEffect, useState } from 'react'

import { SignInPage } from '../features/auth/SignInPage'
import { UserMenu } from '../features/auth/UserMenu'
import { ExecutionResults } from '../features/executions/ExecutionResults'
import { NewExperimentForm } from '../features/experiments/NewExperimentForm'
import { ProviderKeysPage } from '../features/provider-keys/ProviderKeysPage'
import { SystemStatus } from '../features/system-status/SystemStatus'
import { useAuth } from '../shared/auth/context'

type Page = 'experiments' | 'keys'

interface Location {
  page: Page
  executionId: string | null
}

/**
 * Where the user is lives in the URL (?execution=…, ?page=keys), so a refresh,
 * the back button or a shared link reopens it. Two pages don't need a router.
 */
function readLocation(): Location {
  const params = new URLSearchParams(window.location.search)
  return {
    page: params.get('page') === 'keys' ? 'keys' : 'experiments',
    executionId: params.get('execution'),
  }
}

export function App() {
  const { state } = useAuth()
  return (
    <>
      <header className="app-header">
        <div>
          <h1>AI Engineering Workbench</h1>
          <p className="tagline">Configure → run → compare → save → rerun</p>
        </div>
        <UserMenu />
      </header>
      <main>
        {state.status === 'loading' && <p className="muted">Checking your sign-in…</p>}
        {state.status === 'signedOut' && <SignInPage notice={state.notice} />}
        {state.status === 'signedIn' && <Workbench />}
      </main>
    </>
  )
}

function Workbench() {
  const [{ page, executionId }, setLocation] = useState<Location>(readLocation)

  useEffect(() => {
    const onPopState = () => setLocation(readLocation())
    window.addEventListener('popstate', onPopState)
    return () => window.removeEventListener('popstate', onPopState)
  }, [])

  function navigate(change: { page?: Page; executionId?: string }) {
    const url = new URL(window.location.href)
    if (change.page === 'keys') url.searchParams.set('page', 'keys')
    if (change.page === 'experiments') url.searchParams.delete('page')
    if (change.executionId) url.searchParams.set('execution', change.executionId)
    if (url.href !== window.location.href) window.history.pushState(null, '', url)
    setLocation(readLocation())
  }

  return (
    <>
      <nav className="page-nav" aria-label="Pages">
        <NavButton
          current={page === 'experiments'}
          onClick={() => navigate({ page: 'experiments' })}
        >
          Experiments
        </NavButton>
        <NavButton current={page === 'keys'} onClick={() => navigate({ page: 'keys' })}>
          Provider keys
        </NavButton>
      </nav>
      {/* Hidden rather than removed, so a half-written prompt survives a visit to the keys page. */}
      <div className="page" hidden={page !== 'experiments'}>
        <NewExperimentForm
          onStarted={(id) => navigate({ executionId: id })}
          onOpenKeys={() => navigate({ page: 'keys' })}
        />
        {executionId && <ExecutionResults key={executionId} executionId={executionId} />}
        <SystemStatus />
      </div>
      {page === 'keys' && <ProviderKeysPage />}
    </>
  )
}

function NavButton(props: { current: boolean; onClick: () => void; children: ReactNode }) {
  return (
    <button type="button" aria-current={props.current ? 'page' : undefined} onClick={props.onClick}>
      {props.children}
    </button>
  )
}
