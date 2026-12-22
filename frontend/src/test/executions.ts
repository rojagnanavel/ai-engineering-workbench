import type { Execution, Run } from '../features/executions/api'
import type { ExecutionEvent } from '../features/executions/eventStream'

export const EXECUTION_ID = '01a2983b-0000-7000-8000-000000000001'
export const RUN_IDS = [
  '01a2983b-0000-7000-8000-0000000000a1',
  '01a2983b-0000-7000-8000-0000000000a2',
]

function run(position: number, name: string): Run {
  return {
    id: RUN_IDS[position]!,
    position,
    model: {
      id: `model-${position}`,
      display_name: name,
      provider: 'mock',
      provider_model_id: name,
    },
    settings: {},
    status: 'queued',
    output: null,
    finish_reason: null,
    usage: { input_tokens: null, output_tokens: null },
    timing: {
      time_to_first_token_ms: null,
      duration_ms: null,
      started_at: null,
      completed_at: null,
    },
    error: null,
  }
}

export function queuedExecution(overrides: Partial<Execution> = {}): Execution {
  return {
    id: EXECUTION_ID,
    experiment: { id: 'exp-1', name: 'Explain transactions' },
    source_execution_id: null,
    status: 'queued',
    prompt: 'Explain transactions',
    system_prompt: null,
    last_event_sequence: 3,
    created_at: '2026-12-21T10:00:00Z',
    started_at: null,
    completed_at: null,
    runs: [run(0, 'Mock Fast'), run(1, 'Mock Failing')],
    ...overrides,
  }
}

let at = 0
export function event(
  sequence: number,
  type: string,
  runIndex: number | null,
  payload: Record<string, unknown> = {},
): ExecutionEvent {
  at += 1
  return {
    sequence,
    type,
    model_run_id: runIndex === null ? null : RUN_IDS[runIndex]!,
    payload,
    occurred_at: `2026-12-21T10:00:${String(at % 60).padStart(2, '0')}Z`,
  }
}

/** The events after the 3 initial ones: both runs start, stream, and one fails. */
export function runToTheEnd(): ExecutionEvent[] {
  return [
    event(4, 'model_run.started', 0, { attempt: 1 }),
    event(5, 'model_run.started', 1, { attempt: 1 }),
    event(6, 'model_run.delta', 0, { text: 'Hello ' }),
    event(7, 'model_run.delta', 1, { text: 'Partial ' }),
    event(8, 'model_run.delta', 0, { text: 'world.' }),
    event(9, 'model_run.failed', 1, {
      error: {
        code: 'provider_unavailable',
        category: 'provider',
        message: 'The provider is unavailable.',
        retryable: true,
        retry_after_seconds: null,
        provider_request_id: null,
      },
      time_to_first_token_ms: 73,
      duration_ms: 395,
    }),
    event(10, 'model_run.completed', 0, {
      finish_reason: 'stop',
      input_tokens: 3,
      output_tokens: 2,
      time_to_first_token_ms: 120,
      duration_ms: 1500,
    }),
    event(11, 'execution.completed', null, { status: 'partially_failed' }),
  ]
}

export function sseBody(
  events: ExecutionEvent[],
  { close = true, prefix = 'retry: 10\n\n' } = {},
): ReadableStream<Uint8Array> {
  const encoder = new TextEncoder()
  return new ReadableStream({
    async start(controller) {
      controller.enqueue(encoder.encode(prefix))
      for (const e of events) {
        // Split each frame in two chunks, as a network may.
        const frame = `id: ${e.sequence}\nevent: ${e.type}\ndata: ${JSON.stringify(e)}\n\n`
        const cut = Math.floor(frame.length / 2)
        controller.enqueue(encoder.encode(frame.slice(0, cut)))
        await Promise.resolve()
        controller.enqueue(encoder.encode(frame.slice(cut)))
      }
      if (close) controller.close()
    },
  })
}
