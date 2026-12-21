import type { ExecutionStatus, Run, RunStatus } from './api'
import { type StreamState, useLiveExecution } from './useLiveExecution'

const RUN_LABELS: Record<RunStatus, string> = {
  queued: 'Queued',
  running: 'Generating…',
  completed: 'Completed',
  failed: 'Failed',
  cancelled: 'Cancelled',
}

const EXECUTION_LABELS: Record<ExecutionStatus, string> = {
  queued: 'Queued',
  running: 'Running',
  completed: 'Completed',
  partially_failed: 'Partially failed',
  failed: 'Failed',
  cancelled: 'Cancelled',
}

const STREAM_NOTES: Partial<Record<StreamState, string>> = {
  reconnecting: 'Connection lost. Reconnecting…',
  error: 'Live updates stopped. Refresh the page to see the latest results.',
}

function badgeClass(status: string): string {
  if (status === 'completed') return 'badge badge-ok'
  if (status === 'failed' || status === 'partially_failed') return 'badge badge-bad'
  return 'badge badge-pending'
}

const formatMs = (ms: number | null) =>
  ms === null ? '—' : ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`

// Unknown counts show as "—", never 0: the provider simply didn't say (TDD §5).
const formatCount = (n: number | null) => (n === null ? '—' : n.toLocaleString())

export function ExecutionResults({ executionId }: { executionId: string }) {
  const { execution, loadError, stream, streamError } = useLiveExecution(executionId)

  if (loadError) {
    return (
      <section className="card" aria-labelledby="results-heading">
        <h2 id="results-heading">Results</h2>
        <p role="alert" className="error-text">
          {loadError.code === 'not_found' ? 'This execution was not found.' : loadError.message}
        </p>
      </section>
    )
  }
  if (!execution) {
    return (
      <section className="card" aria-busy="true">
        <p>Loading results…</p>
      </section>
    )
  }

  const note = STREAM_NOTES[stream]
  return (
    <section className="results" aria-labelledby="results-heading">
      <div className="results-header">
        <h2 id="results-heading">{execution.experiment.name}</h2>
        <span className={badgeClass(execution.status)} data-testid="execution-status">
          {EXECUTION_LABELS[execution.status]}
        </span>
      </div>
      {note && (
        <p role="status" className="stream-note">
          {note}
          {streamError?.requestId && (
            <span className="request-id"> (request {streamError.requestId})</span>
          )}
        </p>
      )}
      <details className="prompt-details">
        <summary>Prompt</summary>
        {execution.system_prompt && (
          <p>
            <strong>System:</strong> {execution.system_prompt}
          </p>
        )}
        <p className="prompt-text">{execution.prompt}</p>
      </details>
      <div className="run-grid">
        {execution.runs.map((run) => (
          <RunCard key={run.id} run={run} />
        ))}
      </div>
    </section>
  )
}

function RunCard({ run }: { run: Run }) {
  const partial = run.status === 'failed' && run.output
  return (
    <article className="card run-card" aria-label={`${run.model.display_name} result`}>
      <header className="run-header">
        <h3>{run.model.display_name}</h3>
        <span className={badgeClass(run.status)}>{RUN_LABELS[run.status]}</span>
      </header>
      {run.error && (
        <p role="alert" className="error-text">
          {run.error.message}
          {run.error.retryable && ' This may work if you try again.'}
        </p>
      )}
      {partial && <p className="partial-note">Partial output before the failure:</p>}
      <div className="run-output" data-testid={`output-${run.position}`}>
        {run.output ?? (run.status === 'queued' ? 'Waiting for a worker…' : '')}
      </div>
      <dl className="run-metrics">
        <div>
          <dt>Tokens in / out</dt>
          <dd>
            {formatCount(run.usage.input_tokens)} / {formatCount(run.usage.output_tokens)}
          </dd>
        </div>
        <div>
          <dt>First token</dt>
          <dd>{formatMs(run.timing.time_to_first_token_ms)}</dd>
        </div>
        <div>
          <dt>Duration</dt>
          <dd>{formatMs(run.timing.duration_ms)}</dd>
        </div>
        {run.finish_reason && (
          <div>
            <dt>Finish</dt>
            <dd>{run.finish_reason}</dd>
          </div>
        )}
      </dl>
    </article>
  )
}
