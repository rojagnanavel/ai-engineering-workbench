import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'

import { EXECUTION_ID, queuedExecution, runToTheEnd, sseBody } from '../test/executions'
import { renderWithProviders } from '../test/render'
import { server } from '../test/server'
import { App } from './App'

const MODELS = [
  {
    id: 'model-0',
    provider: 'mock',
    provider_model_id: 'mock-fast',
    display_name: 'Mock Fast',
    description: 'Fast mock',
    status: 'active',
    context_window: 4096,
    max_output_tokens: 512,
    capabilities: { streaming: true, system_prompt: true },
  },
  {
    id: 'model-1',
    provider: 'mock',
    provider_model_id: 'mock-failing',
    display_name: 'Mock Failing',
    description: null,
    status: 'active',
    context_window: 4096,
    max_output_tokens: 512,
    capabilities: { streaming: true, system_prompt: false },
  },
]

const EVENTS_URL = `/api/v1/executions/${EXECUTION_ID}/events`

function baseHandlers() {
  return [
    http.get('/health/live', () => HttpResponse.json({ status: 'ok' })),
    http.get('/health/ready', () =>
      HttpResponse.json({ status: 'ready', checks: { database: 'ok' } }),
    ),
    http.get('/api/v1/models', () => HttpResponse.json({ items: MODELS })),
  ]
}

function card(name: string) {
  return screen.getByRole('article', { name: `${name} result` })
}

beforeEach(() => window.history.replaceState(null, '', '/'))

async function fillAndRun(prompt = 'Explain transactions') {
  fireEvent.change(screen.getByLabelText('Prompt'), { target: { value: prompt } })
  fireEvent.click(await screen.findByRole('checkbox', { name: /Mock Fast/ }))
  fireEvent.click(screen.getByRole('checkbox', { name: /Mock Failing/ }))
  fireEvent.click(screen.getByRole('button', { name: 'Run' }))
}

describe('App: run an experiment and watch results', () => {
  it('starts an execution, streams both runs side by side, and puts it in the URL', async () => {
    let posted: { body: unknown; key: string | null } | null = null
    server.use(
      ...baseHandlers(),
      http.post('/api/v1/experiments', async ({ request }) => {
        posted = { body: await request.json(), key: request.headers.get('Idempotency-Key') }
        return HttpResponse.json(
          {
            experiment: { id: 'exp-1', name: 'Explain transactions' },
            execution: { id: EXECUTION_ID, status: 'queued', runs: [] },
            warnings: [],
          },
          { status: 201 },
        )
      }),
      http.get(`/api/v1/executions/${EXECUTION_ID}`, () => HttpResponse.json(queuedExecution())),
      http.get(EVENTS_URL, () => new HttpResponse(sseBody(runToTheEnd()))),
    )
    renderWithProviders(<App />)
    await fillAndRun()

    await waitFor(() =>
      expect(screen.getByTestId('execution-status')).toHaveTextContent('Partially failed'),
    )
    expect(posted).toEqual({
      body: {
        prompt: 'Explain transactions',
        models: [{ model_id: 'model-0' }, { model_id: 'model-1' }],
        run: true,
      },
      key: expect.stringMatching(/^[0-9a-f-]{36}$/),
    })
    expect(window.location.search).toBe(`?execution=${EXECUTION_ID}`)

    const fast = card('Mock Fast')
    expect(within(fast).getByText('Completed')).toBeInTheDocument()
    expect(within(fast).getByTestId('output-0')).toHaveTextContent('Hello world.')
    expect(within(fast).getByText('3 / 2')).toBeInTheDocument() // tokens in / out
    expect(within(fast).getByText('1.5 s')).toBeInTheDocument()

    const failing = card('Mock Failing')
    expect(within(failing).getByText('Failed')).toBeInTheDocument()
    expect(within(failing).getByRole('alert')).toHaveTextContent(
      'The provider is unavailable. This may work if you try again.',
    )
    expect(within(failing).getByText('Partial output before the failure:')).toBeInTheDocument()
    expect(within(failing).getByText('— / —')).toBeInTheDocument() // unknown usage, not zero
  })

  it('after a refresh mid-stream, shows saved text and continues without repeating it', async () => {
    window.history.replaceState(null, '', `/?execution=${EXECUTION_ID}`)
    const loaded = queuedExecution({
      status: 'running',
      last_event_sequence: 6,
      runs: queuedExecution().runs.map((run, i) =>
        i === 0
          ? { ...run, status: 'running' as const, output: 'Hello ' }
          : { ...run, status: 'running' as const },
      ),
    })
    const afterValues: (string | null)[] = []
    server.use(
      ...baseHandlers(),
      http.get(`/api/v1/executions/${EXECUTION_ID}`, () => HttpResponse.json(loaded)),
      http.get(EVENTS_URL, ({ request }) => {
        afterValues.push(new URL(request.url).searchParams.get('after'))
        return new HttpResponse(sseBody(runToTheEnd().filter((e) => e.sequence > 6)))
      }),
    )
    renderWithProviders(<App />)
    await waitFor(() =>
      expect(screen.getByTestId('execution-status')).toHaveTextContent('Partially failed'),
    )
    expect(afterValues).toEqual(['6'])
    expect(screen.getByTestId('output-0').textContent).toBe('Hello world.') // not "Hello Hello world."
    expect(screen.getByTestId('output-1').textContent).toBe('Partial ')
  })

  it('does not open a stream for an execution that already finished', async () => {
    window.history.replaceState(null, '', `/?execution=${EXECUTION_ID}`)
    const finished = runToTheEnd().reduce(
      (state, e) => ({ ...state, last_event_sequence: e.sequence }),
      queuedExecution({ status: 'completed' }),
    )
    let streamed = false
    server.use(
      ...baseHandlers(),
      http.get(`/api/v1/executions/${EXECUTION_ID}`, () => HttpResponse.json(finished)),
      http.get(EVENTS_URL, () => {
        streamed = true
        return new HttpResponse(sseBody([]))
      }),
    )
    renderWithProviders(<App />)
    expect(await screen.findByTestId('execution-status')).toHaveTextContent('Completed')
    await new Promise((resolve) => setTimeout(resolve, 50))
    expect(streamed).toBe(false)
  })

  it('shows an unknown execution in the URL as not found', async () => {
    window.history.replaceState(null, '', '/?execution=missing')
    server.use(
      ...baseHandlers(),
      http.get('/api/v1/executions/missing', () =>
        HttpResponse.json(
          { error: { code: 'not_found', message: 'Execution not found.', request_id: 'r1' } },
          { status: 404 },
        ),
      ),
    )
    renderWithProviders(<App />)
    expect(await screen.findByText('This execution was not found.')).toBeInTheDocument()
  })
})

describe('App: starting an experiment', () => {
  it('lists every problem the API reports, by model name', async () => {
    server.use(
      ...baseHandlers(),
      http.post('/api/v1/experiments', () =>
        HttpResponse.json(
          {
            error: {
              code: 'validation_failed',
              message: "Some selected models or settings can't be used.",
              details: [
                {
                  model_id: 'model-1',
                  code: 'system_prompt_unsupported',
                  field: 'system_prompt',
                  message: "Mock Failing doesn't support a system prompt.",
                },
              ],
              request_id: 'r2',
            },
          },
          { status: 422 },
        ),
      ),
    )
    renderWithProviders(<App />)
    fireEvent.change(screen.getByLabelText(/System prompt/), { target: { value: 'Be brief.' } })
    await fillAndRun()
    const alert = await screen.findByText("Some selected models or settings can't be used.")
    expect(alert.parentElement).toHaveTextContent(
      "Mock Failing: Mock Failing doesn't support a system prompt.",
    )
    expect(window.location.search).toBe('') // nothing started
  })

  it('reuses the Idempotency-Key when retrying the same request, and not for a changed one', async () => {
    const keys: (string | null)[] = []
    server.use(
      ...baseHandlers(),
      http.post('/api/v1/experiments', ({ request }) => {
        keys.push(request.headers.get('Idempotency-Key'))
        return HttpResponse.error() // e.g. a timeout: the client can't know if it arrived
      }),
    )
    renderWithProviders(<App />)
    await fillAndRun()
    await screen.findByText(/Could not reach the API/)
    fireEvent.click(screen.getByRole('button', { name: 'Run' }))
    await waitFor(() => expect(keys).toHaveLength(2))
    fireEvent.change(screen.getByLabelText('Prompt'), { target: { value: 'Something else' } })
    fireEvent.click(screen.getByRole('button', { name: 'Run' }))
    await waitFor(() => expect(keys).toHaveLength(3))
    expect(keys[1]).toBe(keys[0]) // same request: the server would replay, not start twice
    expect(keys[2]).not.toBe(keys[0])
  })

  it('keeps Run disabled until there is a prompt and a model', async () => {
    server.use(...baseHandlers())
    renderWithProviders(<App />)
    const run = screen.getByRole('button', { name: 'Run' })
    expect(run).toBeDisabled()
    fireEvent.change(screen.getByLabelText('Prompt'), { target: { value: '   ' } })
    fireEvent.click(await screen.findByRole('checkbox', { name: /Mock Fast/ }))
    expect(run).toBeDisabled() // whitespace only
    fireEvent.change(screen.getByLabelText('Prompt'), { target: { value: 'Hi' } })
    expect(run).toBeEnabled()
  })
})
