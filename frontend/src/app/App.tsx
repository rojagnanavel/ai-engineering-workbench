import { useEffect, useState } from 'react'

import { SignInPage } from '../features/auth/SignInPage'
import { UserMenu } from '../features/auth/UserMenu'

import { ExecutionResults } from '../features/executions/ExecutionResults'
import { NewExperimentForm } from '../features/experiments/NewExperimentForm'
import { SystemStatus } from '../features/system-status/SystemStatus'
import { useAuth } from '../shared/auth/context'

const PARAM = 'execution'

/** The open execution lives in the URL (?execution=…), so a refresh or a shared link reopens it. */
function readExecutionId(): string | null {
  return new URLSearchParams(window.location.search).get(PARAM)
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
  const [executionId, setExecutionId] = useState<string | null>(readExecutionId)

  useEffect(() => {
    const onPopState = () => setExecutionId(readExecutionId())
    window.addEventListener('popstate', onPopState)
    return () => window.removeEventListener('popstate', onPopState)
  }, [])

  function openExecution(id: string) {
    const url = new URL(window.location.href)
    url.searchParams.set(PARAM, id)
    window.history.pushState(null, '', url)
    setExecutionId(id)
  }

  return (
    <>
      <NewExperimentForm onStarted={openExecution} />
      {executionId && <ExecutionResults key={executionId} executionId={executionId} />}
      <SystemStatus />
    </>
  )
}
