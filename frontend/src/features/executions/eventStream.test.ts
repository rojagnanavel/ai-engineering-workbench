import { http, HttpResponse } from 'msw'

import { server } from '../../test/server'
import { EXECUTION_ID, runToTheEnd, sseBody } from '../../test/executions'
import { ApiError } from '../../shared/api/errors'
import { type ExecutionEvent, followExecutionEvents } from './eventStream'

const EVENTS_URL = `/api/v1/executions/${EXECUTION_ID}/events`
const noSleep = () => Promise.resolve()

function collect(after = 3) {
  const events: ExecutionEvent[] = []
  const controller = new AbortController()
  const done = followExecutionEvents(EXECUTION_ID, {
    after,
    signal: controller.signal,
    onEvent: (e) => events.push(e),
    sleep: noSleep,
  })
  return { events, done, controller }
}

describe('followExecutionEvents', () => {
  it('delivers every event, then stops at execution.completed', async () => {
    server.use(
      http.get(
        EVENTS_URL,
        () =>
          new HttpResponse(sseBody(runToTheEnd()), {
            headers: { 'Content-Type': 'text/event-stream' },
          }),
      ),
    )
    const { events, done } = collect()
    await done
    expect(events.map((e) => e.sequence)).toEqual([4, 5, 6, 7, 8, 9, 10, 11])
  })

  it('reconnects after a drop and resumes exactly after the last event', async () => {
    const all = runToTheEnd()
    const seen: { after: string | null; lastEventId: string | null }[] = []
    server.use(
      http.get(EVENTS_URL, ({ request }) => {
        const after = new URL(request.url).searchParams.get('after')
        seen.push({ after, lastEventId: request.headers.get('Last-Event-ID') })
        const remaining = all.filter((e) => e.sequence > Number(after))
        // First connection drops after 3 events (no execution.completed yet).
        const batch = seen.length === 1 ? remaining.slice(0, 3) : remaining
        return new HttpResponse(sseBody(batch), {
          headers: { 'Content-Type': 'text/event-stream' },
        })
      }),
    )
    const { events, done } = collect()
    await done
    expect(seen).toEqual([
      { after: '3', lastEventId: '3' },
      { after: '6', lastEventId: '6' },
    ])
    expect(events.map((e) => e.sequence)).toEqual([4, 5, 6, 7, 8, 9, 10, 11]) // no gap, no repeat
  })

  it('sends the access token', async () => {
    let authorization: string | null = null
    server.use(
      http.get(EVENTS_URL, ({ request }) => {
        authorization = request.headers.get('Authorization')
        return new HttpResponse(sseBody(runToTheEnd()))
      }),
    )
    vi.stubEnv('VITE_DEV_AUTH_TOKEN', 'dev-local-token')
    await collect().done
    vi.unstubAllEnvs()
    expect(authorization).toBe('Bearer dev-local-token')
  })

  it('gives up on a permanent error such as 404', async () => {
    server.use(
      http.get(EVENTS_URL, () =>
        HttpResponse.json(
          { error: { code: 'not_found', message: 'Execution not found.', request_id: 'r1' } },
          { status: 404 },
        ),
      ),
    )
    await expect(collect().done).rejects.toMatchObject({ code: 'not_found', status: 404 })
  })

  it('retries when the API is unreachable', async () => {
    let calls = 0
    server.use(
      http.get(EVENTS_URL, () => {
        calls += 1
        return calls < 3 ? HttpResponse.error() : new HttpResponse(sseBody(runToTheEnd()))
      }),
    )
    await collect().done
    expect(calls).toBe(3)
  })

  it('stops when aborted', async () => {
    server.use(http.get(EVENTS_URL, () => new HttpResponse(sseBody([], { close: false }))))
    const { done, controller } = collect()
    controller.abort(new DOMException('left the page', 'AbortError'))
    await expect(done).rejects.toBeInstanceOf(DOMException)
    expect(ApiError).toBeDefined()
  })
})
