import { useQuery } from '@tanstack/react-query'
import { useEffect, useState } from 'react'

import { ApiError } from '../../shared/api/errors'
import { type Execution, getExecution, TERMINAL_STATUSES } from './api'
import { followExecutionEvents, type StreamOptions } from './eventStream'
import { applyEvent } from './executionState'

export type StreamState = 'idle' | 'live' | 'reconnecting' | 'done' | 'error'

export interface LiveExecution {
  execution: Execution | undefined
  loadError: ApiError | null
  stream: StreamState
  streamError: ApiError | null
}

/**
 * Load an execution, then follow its events from exactly where the load left off.
 *
 * 1. GET /executions/{id}: the results so far and `last_event_sequence`.
 * 2. Stream events after that sequence and apply each to the loaded state.
 *
 * This is also how a refresh works: the page reloads, step 1 returns whatever
 * was already generated, and step 2 continues from there.
 */
export function useLiveExecution(
  executionId: string,
  streamOptions: Pick<StreamOptions, 'sleep'> = {},
): LiveExecution {
  const query = useQuery({
    queryKey: ['execution', executionId],
    queryFn: ({ signal }) => getExecution(executionId, signal),
    // The stream keeps it current; refetching would race with it.
    staleTime: Infinity,
    refetchOnWindowFocus: false,
  })
  const loaded = query.data
  const { sleep } = streamOptions
  // Everything below is keyed by the loaded object. A new load (another
  // execution, or a refetch) starts from it again without a reset effect:
  // stale state for an old load is simply ignored during render.
  const [live, setLive] = useState<{ base: Execution; execution: Execution } | null>(null)
  const [streamState, setStreamState] = useState<{
    base: Execution
    state: StreamState
    error: ApiError | null
  } | null>(null)

  useEffect(() => {
    if (!loaded || TERMINAL_STATUSES.has(loaded.status)) return // nothing to follow
    const controller = new AbortController()
    const report = (state: StreamState, error: ApiError | null = null) =>
      setStreamState({ base: loaded, state, error })
    followExecutionEvents(loaded.id, {
      after: loaded.last_event_sequence,
      signal: controller.signal,
      onEvent: (event) => {
        report('live')
        setLive((current) => {
          const from = current?.base === loaded ? current.execution : loaded
          return { base: loaded, execution: applyEvent(from, event) }
        })
      },
      onReconnecting: () => report('reconnecting'),
      ...(sleep ? { sleep } : {}),
    })
      .then(() => report('done'))
      .catch((error: unknown) => {
        if (controller.signal.aborted) return // unmounted or switched executions
        report('error', error instanceof ApiError ? error : null)
      })
    return () => controller.abort()
  }, [loaded, sleep])

  const current = streamState && streamState.base === loaded ? streamState : null
  const stream: StreamState = current
    ? current.state
    : !loaded
      ? 'idle'
      : TERMINAL_STATUSES.has(loaded.status)
        ? 'done'
        : 'live'

  return {
    execution: live && live.base === loaded ? live.execution : loaded,
    loadError: query.error instanceof ApiError ? query.error : null,
    stream,
    streamError: current?.error ?? null,
  }
}
