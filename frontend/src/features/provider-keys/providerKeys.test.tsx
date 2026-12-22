import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'

import { App } from '../../app/App'
import { renderWithProviders } from '../../test/render'
import { server } from '../../test/server'
import type { ProviderConnection, ProviderInfo } from './api'
import { ProviderKeysPage } from './ProviderKeysPage'

// Built at runtime, so secret scanners don't mistake it for a real key.
const NEW_KEY = ['test', 'key', 'abcdefgh', 'WXYZ'].join('-')

const connection = (over: Partial<ProviderConnection> = {}): ProviderConnection => ({
  status: 'active',
  key_hint: '…OLD1',
  validated_at: '2026-12-20T10:00:00Z',
  created_at: '2026-12-20T10:00:00Z',
  updated_at: '2026-12-20T10:00:00Z',
  ...over,
})

/** A tiny in-memory stand-in for /api/v1/providers. */
function fakeProviders(initial: ProviderConnection | null) {
  const openai: ProviderInfo = {
    provider: 'openai',
    display_name: 'OpenAI',
    key_required: true,
    connection: initial,
  }
  const saved: unknown[] = []
  server.use(
    http.get('/api/v1/providers', () => HttpResponse.json({ providers: [openai] })),
    http.put('/api/v1/providers/openai/connection', async ({ request }) => {
      saved.push(await request.json())
      const replaced = openai.connection !== null
      openai.connection = connection({ key_hint: '…WXYZ' })
      return HttpResponse.json(
        { provider: 'openai', connection: openai.connection, replaced },
        { status: replaced ? 200 : 201 },
      )
    }),
    http.delete('/api/v1/providers/openai/connection', () => {
      openai.connection = null
      return new HttpResponse(null, { status: 204 })
    }),
  )
  return { saved, openai }
}

function refuseSave(status: number, code: string, message: string) {
  server.use(
    http.put('/api/v1/providers/openai/connection', () =>
      HttpResponse.json({ error: { code, message, details: null } }, { status }),
    ),
  )
}

const card = () => screen.findByRole('article', { name: 'OpenAI' })

async function enterKey(open: string, label: string, key: string) {
  fireEvent.click(within(await card()).getByRole('button', { name: open }))
  fireEvent.change(screen.getByLabelText(label), { target: { value: key } })
  fireEvent.click(screen.getByRole('button', { name: 'Check and save' }))
}

describe('ProviderKeysPage', () => {
  it('connects a provider, then shows only the last four characters', async () => {
    const { saved } = fakeProviders(null)
    renderWithProviders(<ProviderKeysPage />)
    expect(await screen.findByText('Not connected')).toBeInTheDocument()
    await enterKey('Connect', 'API key', `  ${NEW_KEY}\n`)
    expect(await screen.findByText('OpenAI connected.')).toBeInTheDocument()
    expect(saved).toEqual([{ api_key: NEW_KEY }]) // trimmed
    expect(screen.getByText('…WXYZ')).toBeInTheDocument()
    expect(screen.getByText('Connected')).toBeInTheDocument()
  })

  it('leaves no trace of the key in the page, the query library or browser storage', async () => {
    fakeProviders(null)
    const { queryClient, container } = renderWithProviders(<ProviderKeysPage />)
    await enterKey('Connect', 'API key', NEW_KEY)
    await screen.findByText('OpenAI connected.')
    const kept = JSON.stringify([
      queryClient
        .getMutationCache()
        .getAll()
        .map((m) => m.state),
      queryClient
        .getQueryCache()
        .getAll()
        .map((q) => q.state),
      { ...localStorage },
      { ...sessionStorage },
      window.location.href,
      container.innerHTML,
    ])
    expect(kept).not.toContain(NEW_KEY)
    // Reopening the form starts empty.
    fireEvent.click(screen.getByRole('button', { name: 'Replace key' }))
    expect(screen.getByLabelText('New API key')).toHaveValue('')
  })

  it('hides the key while typing and asks the browser not to store it', async () => {
    fakeProviders(null)
    renderWithProviders(<ProviderKeysPage />)
    fireEvent.click(within(await card()).getByRole('button', { name: 'Connect' }))
    const input = screen.getByLabelText('API key')
    expect(input).toHaveAttribute('type', 'password')
    expect(input).toHaveAttribute('autocomplete', 'off')
  })

  it.each([
    [422, 'provider_key_invalid', 'The provider rejected the API key.'],
    [503, 'provider_key_check_failed', "The key couldn't be checked."],
  ])('on %i %s, says the working key is unchanged', async (status, code, message) => {
    fakeProviders(connection())
    refuseSave(status, code, message)
    renderWithProviders(<ProviderKeysPage />)
    await enterKey('Replace key', 'New API key', NEW_KEY)
    expect(await screen.findByRole('alert')).toHaveTextContent(
      `${message} Your current key is unchanged and still in use.`,
    )
    expect(screen.getByText('…OLD1')).toBeInTheDocument()
  })

  it.each([
    ['a first key', null],
    ['a key the provider already rejected', connection({ status: 'invalid' })],
  ])('does not claim a working key exists when replacing %s', async (_, existing) => {
    fakeProviders(existing)
    refuseSave(422, 'provider_key_invalid', 'The provider rejected the API key.')
    renderWithProviders(<ProviderKeysPage />)
    await enterKey(
      existing ? 'Replace key' : 'Connect',
      existing ? 'New API key' : 'API key',
      NEW_KEY,
    )
    expect((await screen.findByRole('alert')).textContent).toBe(
      'The provider rejected the API key.',
    )
  })

  it.each([
    ['short', 'That looks too short to be an API key.'],
    ['has a space inside', "An API key can't contain spaces."],
  ])('catches an obvious mistake (%s) without sending it', async (key, message) => {
    const { saved } = fakeProviders(null)
    renderWithProviders(<ProviderKeysPage />)
    await enterKey('Connect', 'API key', key)
    expect(await screen.findByRole('alert')).toHaveTextContent(message)
    expect(saved).toEqual([])
  })

  it('removes a key only after confirmation', async () => {
    const { openai } = fakeProviders(connection())
    renderWithProviders(<ProviderKeysPage />)
    fireEvent.click(within(await card()).getByRole('button', { name: 'Remove' }))
    expect(openai.connection).not.toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Keep key' }))
    fireEvent.click(screen.getByRole('button', { name: 'Remove' }))
    fireEvent.click(screen.getByRole('button', { name: 'Remove key' }))
    expect(await screen.findByText('OpenAI key removed.')).toBeInTheDocument()
    expect(screen.getByText('Not connected')).toBeInTheDocument()
  })

  it('treats a key already removed elsewhere as removed', async () => {
    const { openai } = fakeProviders(connection())
    server.use(
      http.delete('/api/v1/providers/openai/connection', () => {
        openai.connection = null
        return HttpResponse.json(
          { error: { code: 'not_connected', message: 'No key is stored.' } },
          { status: 404 },
        )
      }),
    )
    renderWithProviders(<ProviderKeysPage />)
    fireEvent.click(within(await card()).getByRole('button', { name: 'Remove' }))
    fireEvent.click(screen.getByRole('button', { name: 'Remove key' }))
    expect(await screen.findByText('OpenAI key removed.')).toBeInTheDocument()
  })

  it('points out a key the provider has stopped accepting', async () => {
    fakeProviders(connection({ status: 'invalid' }))
    renderWithProviders(<ProviderKeysPage />)
    expect(await screen.findByText('Needs a new key')).toBeInTheDocument()
  })
})

describe('getting to the page', () => {
  beforeEach(() => {
    window.history.replaceState(null, '', '/')
    fakeProviders(null)
    server.use(
      http.get('/health/live', () => HttpResponse.json({ status: 'ok' })),
      http.get('/health/ready', () => HttpResponse.json({ status: 'ready', checks: {} })),
      http.get('/api/v1/models', () =>
        HttpResponse.json({
          items: [
            {
              id: 'm1',
              provider: 'openai',
              provider_model_id: 'gpt-test',
              display_name: 'GPT Test',
              description: null,
              status: 'active',
              context_window: null,
              max_output_tokens: null,
              capabilities: { streaming: true, system_prompt: true },
            },
          ],
        }),
      ),
    )
  })

  it('a run refused for a missing key links here, and the prompt survives the trip', async () => {
    server.use(
      http.post('/api/v1/experiments', () =>
        HttpResponse.json(
          {
            error: {
              code: 'selection_invalid',
              message: "This selection can't be run.",
              details: [
                {
                  model_id: 'm1',
                  code: 'provider_not_connected',
                  field: null,
                  message: 'Connect your OpenAI API key before running GPT Test.',
                },
              ],
            },
          },
          { status: 422 },
        ),
      ),
    )
    renderWithProviders(<App />)
    fireEvent.change(screen.getByLabelText('Prompt'), { target: { value: 'Keep me' } })
    fireEvent.click(await screen.findByRole('checkbox', { name: /GPT Test/ }))
    fireEvent.click(screen.getByRole('button', { name: 'Run' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Open provider keys' }))
    expect(await screen.findByRole('heading', { name: 'Provider keys' })).toBeInTheDocument()
    expect(window.location.search).toBe('?page=keys')
    fireEvent.click(screen.getByRole('button', { name: 'Experiments' }))
    expect(screen.getByLabelText('Prompt')).toHaveValue('Keep me')
    expect(window.location.search).toBe('')
  })

  it('opens from its URL, and the back button leaves it', async () => {
    window.history.replaceState(null, '', '/?page=keys&execution=')
    renderWithProviders(<App />)
    expect(await card()).toBeInTheDocument()
    window.history.replaceState(null, '', '/')
    fireEvent.popState(window)
    await waitFor(() =>
      expect(screen.queryByRole('heading', { name: 'Provider keys' })).not.toBeInTheDocument(),
    )
  })
})
