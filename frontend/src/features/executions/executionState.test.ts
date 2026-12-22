import { event, queuedExecution, runToTheEnd } from '../../test/executions'
import { applyEvent } from './executionState'

const applyAll = (events = runToTheEnd()) => events.reduce(applyEvent, queuedExecution())

describe('applyEvent', () => {
  it('builds the final state from the event sequence', () => {
    const final = applyAll()
    expect(final.status).toBe('partially_failed')
    expect(final.last_event_sequence).toBe(11)
    const [fast, failing] = final.runs
    expect(fast).toMatchObject({
      status: 'completed',
      output: 'Hello world.',
      finish_reason: 'stop',
      usage: { input_tokens: 3, output_tokens: 2 },
    })
    expect(fast!.timing.duration_ms).toBe(1500)
    expect(failing).toMatchObject({ status: 'failed', output: 'Partial ' })
    expect(failing!.error?.code).toBe('provider_unavailable')
    expect(failing!.timing).toMatchObject({ time_to_first_token_ms: 73, duration_ms: 395 })
  })

  it('ignores events at or below the loaded sequence, so text is never doubled', () => {
    const events = runToTheEnd()
    const once = applyAll(events)
    const twice = events.reduce(applyEvent, once)
    expect(twice).toBe(once) // unchanged, same object
    expect(applyEvent(queuedExecution(), event(3, 'model_run.delta', 0, { text: 'old' }))).toEqual(
      queuedExecution(),
    )
  })

  it('shows the execution as running once any run starts', () => {
    const started = applyEvent(queuedExecution(), event(4, 'model_run.started', 0))
    expect(started.status).toBe('running')
    expect(started.runs[0]!.status).toBe('running')
    expect(started.runs[1]!.status).toBe('queued')
  })

  it('leaves state alone for event types it does not know', () => {
    const next = applyEvent(queuedExecution(), event(4, 'model_run.something_new', 0))
    expect(next.runs).toEqual(queuedExecution().runs)
    expect(next.last_event_sequence).toBe(4)
  })
})
