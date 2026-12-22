import { ApiError } from '../../shared/api/errors'
import { apiFetch, apiHeaders, errorFromResponse } from '../../shared/api/client'
import { SseParser } from '../../shared/api/sse'

// Mirrors backend/app/api/execution_events.py: one persisted execution event.
export interface ExecutionEvent {
  sequence: number
  type: string
  model_run_id: string | null
  payload: Record<string, unknown>
  occurred_at: string
}

export interface StreamOptions {
  /** Resume after this sequence: `last_event_sequence` from GET /executions/{id}. */
  after: number
  signal: AbortSignal
  onEvent: (event: ExecutionEvent) => void
  /** Called when the connection drops and a reconnect is scheduled. */
  onReconnecting?: (attempt: number) => void
  /** Injected in tests so reconnect delays don't slow them down. */
  sleep?: (ms: number, signal: AbortSignal) => Promise<void>
  maxReconnectDelayMs?: number
}

const FINAL_EVENT = 'execution.completed'

const defaultSleep = (ms: number, signal: AbortSignal) =>
  new Promise<void>((resolve, reject) => {
    const timer = setTimeout(resolve, ms)
    signal.addEventListener(
      'abort',
      () => {
        clearTimeout(timer)
        reject(signal.reason)
      },
      { once: true },
    )
  })

/**
 * Follow an execution's events until it finishes (resolves) or a permanent
 * error (rejects with ApiError: 401, 404, ...). Aborting the signal rejects
 * with the abort reason.
 *
 * The server may close the stream before the end (deploys, the max stream
 * duration) and networks drop. Either way this reconnects with Last-Event-ID
 * set to the last sequence it delivered, so nothing is missed or repeated:
 * the backend numbers events gap-free per execution (ADR-014).
 */
export async function followExecutionEvents(
  executionId: string,
  options: StreamOptions,
): Promise<void> {
  const sleep = options.sleep ?? defaultSleep
  const maxDelay = options.maxReconnectDelayMs ?? 15_000
  let lastSequence = options.after
  let retryMs = 3_000
  let failures = 0

  for (;;) {
    let finished = false
    try {
      finished = await readOnce()
      failures = 0 // a stream that opened resets the backoff, even if it later closed
    } catch (error) {
      if (options.signal.aborted) throw options.signal.reason
      // 4xx won't fix itself by retrying (deleted execution, signed out).
      if (error instanceof ApiError && error.status >= 400 && error.status < 500) throw error
      failures += 1
    }
    if (finished) return
    options.onReconnecting?.(failures)
    await sleep(Math.min(retryMs * 2 ** Math.max(failures - 1, 0), maxDelay), options.signal)
  }

  /** One connection. True once the final event has been delivered. */
  async function readOnce(): Promise<boolean> {
    const response = await apiFetch(
      `/api/v1/executions/${encodeURIComponent(executionId)}/events?after=${lastSequence}`,
      {
        headers: await apiHeaders({
          Accept: 'text/event-stream',
          'Last-Event-ID': String(lastSequence),
        }),
        signal: options.signal,
      },
    )
    if (!response.ok || !response.body) {
      throw errorFromResponse(response, await response.json().catch(() => null))
    }
    const parser = new SseParser()
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
    try {
      for (;;) {
        const { value, done } = await reader.read()
        if (done) return false // closed before the end: reconnect
        const { messages, retryMs: retry } = parser.push(value)
        if (retry !== null) retryMs = retry
        for (const message of messages) {
          const event = JSON.parse(message.data) as ExecutionEvent
          if (event.sequence <= lastSequence) continue // defensive: never apply twice
          lastSequence = event.sequence
          options.onEvent(event)
          if (event.type === FINAL_EVENT) return true
        }
      }
    } finally {
      await reader.cancel().catch(() => undefined)
    }
  }
}
