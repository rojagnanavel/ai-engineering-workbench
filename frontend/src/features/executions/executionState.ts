import type { Execution, ExecutionStatus, Run, RunError } from './api'
import type { ExecutionEvent } from './eventStream'

/**
 * Applies streamed events to the execution loaded from GET /executions/{id}.
 *
 * A pure function, so it's tested without React or a network. The loaded
 * execution already contains everything up to `last_event_sequence` (the
 * backend reads both in one snapshot, step 3.5); events at or below that
 * sequence are ignored, so applying one twice can never duplicate text.
 */
export function applyEvent(execution: Execution, event: ExecutionEvent): Execution {
  if (event.sequence <= execution.last_event_sequence) return execution
  const next: Execution = { ...execution, last_event_sequence: event.sequence }
  const payload = event.payload

  if (event.type === 'execution.completed') {
    return { ...next, status: payload.status as ExecutionStatus, completed_at: event.occurred_at }
  }
  if (!event.model_run_id) return next

  const runs = next.runs.map((run): Run => {
    if (run.id !== event.model_run_id) return run
    switch (event.type) {
      case 'model_run.queued':
        // Also sent when a run is requeued after a worker crash (never submitted, no output).
        return { ...run, status: 'queued' }
      case 'model_run.started':
        return {
          ...run,
          status: 'running',
          timing: { ...run.timing, started_at: event.occurred_at },
        }
      case 'model_run.delta':
        return { ...run, output: (run.output ?? '') + String(payload.text ?? '') }
      case 'model_run.completed':
        return {
          ...run,
          status: 'completed',
          finish_reason: (payload.finish_reason as string | null) ?? null,
          usage: {
            input_tokens: (payload.input_tokens as number | null) ?? null,
            output_tokens: (payload.output_tokens as number | null) ?? null,
          },
          timing: {
            ...run.timing,
            time_to_first_token_ms: (payload.time_to_first_token_ms as number | null) ?? null,
            duration_ms: (payload.duration_ms as number | null) ?? null,
            completed_at: event.occurred_at,
          },
        }
      case 'model_run.failed':
        return {
          ...run,
          status: 'failed',
          error: (payload.error as RunError | undefined) ?? null,
          // Absent when a crashed worker's run was recovered: nobody measured it.
          timing: {
            ...run.timing,
            time_to_first_token_ms: (payload.time_to_first_token_ms as number | null) ?? null,
            duration_ms: (payload.duration_ms as number | null) ?? null,
            completed_at: event.occurred_at,
          },
        }
      default:
        return run // event types added later (e.g. cancellation) don't break old clients
    }
  })

  // The stored execution status only changes at the end (ADR-013); show "running"
  // as soon as any run has started.
  const status: ExecutionStatus =
    next.status === 'queued' && runs.some((r) => r.status !== 'queued') ? 'running' : next.status
  return { ...next, status, runs }
}
