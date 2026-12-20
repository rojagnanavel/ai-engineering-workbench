import { SystemStatus } from '../features/system-status/SystemStatus'

export function App() {
  return (
    <>
      <header className="app-header">
        <h1>AI Engineering Workbench</h1>
        <p className="tagline">Configure → run → compare → save → rerun</p>
      </header>
      <main>
        <SystemStatus />
      </main>
    </>
  )
}
