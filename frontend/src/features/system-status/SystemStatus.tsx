import { useQuery } from '@tanstack/react-query'

import { ApiError } from '../../shared/api/errors'
import { getLiveness, getReadiness } from './api'

const POLL_INTERVAL_MS = 10_000

type Tone = 'ok' | 'bad' | 'pending'

function StatusRow({ label, tone, text }: { label: string; tone: Tone; text: string }) {
  return (
    <div className="status-row">
      <dt>{label}</dt>
      <dd>
        <span className={`badge badge-${tone}`}>{text}</span>
      </dd>
    </div>
  )
}

/**
 * Developer-facing status panel: proves the browser -> Vite proxy -> FastAPI ->
 * PostgreSQL path works end to end. It also exercises the API client and the
 * query setup every later feature will use.
 */
export function SystemStatus() {
  const live = useQuery({
    queryKey: ['health', 'live'],
    queryFn: ({ signal }) => getLiveness(signal),
    refetchInterval: POLL_INTERVAL_MS,
  })
  const ready = useQuery({
    queryKey: ['health', 'ready'],
    queryFn: ({ signal }) => getReadiness(signal),
    refetchInterval: POLL_INTERVAL_MS,
  })

  const apiRow: { tone: Tone; text: string } = live.isPending
    ? { tone: 'pending', text: 'Checking…' }
    : live.isError
      ? { tone: 'bad', text: 'Unreachable' }
      : { tone: 'ok', text: 'Running' }

  const database = ready.data?.checks.database
  const dbRow: { tone: Tone; text: string } =
    ready.isPending || live.isPending
      ? { tone: 'pending', text: 'Checking…' }
      : ready.isError
        ? { tone: 'pending', text: 'Unknown' } // can't tell while the API itself is down
        : database === 'ok'
          ? { tone: 'ok', text: 'Connected' }
          : { tone: 'bad', text: 'Unavailable' }

  const error = live.error ?? ready.error
  return (
    <section aria-labelledby="system-status-heading" className="card">
      <h2 id="system-status-heading">System status</h2>
      <dl>
        <StatusRow label="API" {...apiRow} />
        <StatusRow label="Database" {...dbRow} />
      </dl>
      {error instanceof ApiError && (
        <p role="alert" className="error-text">
          {error.message}
          {error.requestId && <span className="request-id"> (request {error.requestId})</span>}
        </p>
      )}
    </section>
  )
}
