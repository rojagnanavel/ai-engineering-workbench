import { fireEvent, screen, waitFor } from '@testing-library/react'
import { http, HttpResponse } from 'msw'

import { App } from '../../app/App'
import { getJson } from '../../shared/api/client'
import { setAuthClient } from '../../shared/auth/token'
import { AuthFailure } from '../../shared/auth/types'
import { ALICE, FakeAuthClient } from '../../test/auth'
import { renderWithProviders } from '../../test/render'
import { server } from '../../test/server'

function workbenchHandlers(seen: { authorization: (string | null)[] } = { authorization: [] }) {
  return [
    http.get('/health/live', () => HttpResponse.json({ status: 'ok' })),
    http.get('/health/ready', () =>
      HttpResponse.json({ status: 'ready', checks: { database: 'ok' } }),
    ),
    http.get('/api/v1/models', ({ request }) => {
      seen.authorization.push(request.headers.get('Authorization'))
      return HttpResponse.json({ items: [] })
    }),
  ]
}

async function signIn(email = 'alice@example.com', password = 'correct horse') {
  fireEvent.change(screen.getByLabelText('Email'), { target: { value: email } })
  fireEvent.change(screen.getByLabelText('Password'), { target: { value: password } })
  fireEvent.click(screen.getByRole('button', { name: 'Sign in' }))
}

describe('signed out', () => {
  it('shows only the sign-in page and calls no API', () => {
    // MSW fails the test on any request without a handler; none are registered.
    renderWithProviders(<App />, { auth: new FakeAuthClient() })
    expect(screen.getByRole('heading', { name: 'Sign in' })).toBeInTheDocument()
    expect(screen.queryByLabelText('Prompt')).not.toBeInTheDocument()
  })

  it('shows a neutral message while the stored session is being checked', () => {
    renderWithProviders(<App />, { auth: new FakeAuthClient({ status: 'loading' }) })
    expect(screen.getByText('Checking your sign-in…')).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Sign in' })).not.toBeInTheDocument()
  })
})

describe('signing in', () => {
  it('with email and password opens the workbench, sending the access token', async () => {
    const seen = { authorization: [] as (string | null)[] }
    server.use(...workbenchHandlers(seen))
    const auth = new FakeAuthClient()
    renderWithProviders(<App />, { auth })
    await signIn(' alice@example.com ')
    expect(await screen.findByLabelText('Prompt')).toBeInTheDocument()
    expect(auth.calls).toEqual(['signIn:alice@example.com']) // trimmed
    expect(screen.getByText(ALICE.email!)).toBeInTheDocument()
    await waitFor(() => expect(seen.authorization).toContain('Bearer alice-access-token'))
  })

  it('shows the failure message and stays on the sign-in page', async () => {
    const auth = new FakeAuthClient()
    auth.signInImpl = () => Promise.reject(new AuthFailure('Email or password is incorrect.'))
    renderWithProviders(<App />, { auth })
    await signIn()
    expect(await screen.findByRole('alert')).toHaveTextContent('Email or password is incorrect.')
    expect(screen.queryByLabelText('Prompt')).not.toBeInTheDocument()
  })

  it('never shows an unexpected error message to the user', async () => {
    const auth = new FakeAuthClient()
    auth.signInImpl = () => Promise.reject(new Error('internal: db row 42 for alice'))
    renderWithProviders(<App />, { auth })
    await signIn()
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Something went wrong. Please try again.',
    )
  })

  it('with Google starts the redirect', async () => {
    const auth = new FakeAuthClient()
    auth.googleEnabled = true
    renderWithProviders(<App />, { auth })
    fireEvent.click(screen.getByRole('button', { name: 'Continue with Google' }))
    await waitFor(() => expect(auth.calls).toEqual(['google']))
  })

  it('does not offer Google unless it is enabled', () => {
    renderWithProviders(<App />, { auth: new FakeAuthClient() })
    expect(screen.getByRole('button', { name: 'Sign in' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Google/ })).not.toBeInTheDocument()
  })

  it('shows the notice the auth layer leaves, e.g. after a failed redirect', () => {
    const auth = new FakeAuthClient({ status: 'signedOut', notice: 'Sign-in did not complete.' })
    renderWithProviders(<App />, { auth })
    expect(screen.getByText('Sign-in did not complete.')).toBeInTheDocument()
  })
})

describe('creating an account', () => {
  it('asks the user to confirm by email, without saying whether the address exists', async () => {
    const auth = new FakeAuthClient()
    renderWithProviders(<App />, { auth })
    fireEvent.click(screen.getByRole('button', { name: 'Create an account' }))
    const password = screen.getByLabelText('Password')
    expect(password).toHaveAttribute('autocomplete', 'new-password')
    expect(password).toHaveAttribute('minlength', '8')
    fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'new@example.com' } })
    fireEvent.change(password, { target: { value: 'a long password' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create account' }))
    expect(await screen.findByRole('heading', { name: 'Check your email' })).toBeInTheDocument()
    expect(
      screen.getByText(
        (_, el) =>
          el?.tagName === 'P' && /If new@example\.com can be registered/.test(el.textContent ?? ''),
      ),
    ).toBeInTheDocument()
    expect(auth.calls).toEqual(['signUp:new@example.com'])
  })
})

describe('signed in', () => {
  it('signing out returns to sign-in and forgets cached data', async () => {
    server.use(...workbenchHandlers())
    const auth = new FakeAuthClient({ status: 'signedIn', user: ALICE })
    const { queryClient } = renderWithProviders(<App />, { auth })
    await screen.findByLabelText('Prompt')
    await waitFor(() => expect(queryClient.getQueryCache().getAll().length).toBeGreaterThan(0))
    fireEvent.click(screen.getByRole('button', { name: 'Sign out' }))
    expect(await screen.findByRole('heading', { name: 'Sign in' })).toBeInTheDocument()
    expect(queryClient.getQueryCache().getAll()).toHaveLength(0)
  })

  it('a 401 from the API ends the session with an explanation', async () => {
    server.use(...workbenchHandlers())
    // Registered last, so it takes precedence over the 200 handler above.
    server.use(
      http.get('/api/v1/models', () =>
        HttpResponse.json(
          { error: { code: 'unauthenticated', message: 'Authentication required.' } },
          { status: 401 },
        ),
      ),
    )
    const auth = new FakeAuthClient({ status: 'signedIn', user: ALICE })
    renderWithProviders(<App />, { auth })
    expect(
      await screen.findByText('Your session has ended. Please sign in again.'),
    ).toBeInTheDocument()
    expect(auth.calls).toContain('unauthorized')
  })

  it('a 503 auth_unavailable does not sign the user out', async () => {
    server.use(
      http.get('/health/ready', () => HttpResponse.json({ status: 'ready', checks: {} })),
      http.get('/health/live', () => HttpResponse.json({ status: 'ok' })),
    )
    server.use(
      http.get('/api/v1/models', () =>
        HttpResponse.json(
          { error: { code: 'auth_unavailable', message: "Sign-in can't be checked right now." } },
          { status: 503 },
        ),
      ),
    )
    const auth = new FakeAuthClient({ status: 'signedIn', user: ALICE })
    setAuthClient(auth)
    await expect(getJson('/api/v1/models')).rejects.toMatchObject({ code: 'auth_unavailable' })
    expect(auth.calls).not.toContain('unauthorized')
  })

  it('a 401 to a request without a token does not trigger a sign-out', async () => {
    server.use(
      http.get('/api/v1/models', () =>
        HttpResponse.json({ error: { code: 'unauthenticated', message: 'x' } }, { status: 401 }),
      ),
    )
    const auth = new FakeAuthClient({ status: 'signedIn', user: ALICE })
    auth.token = null
    setAuthClient(auth)
    await expect(getJson('/api/v1/models')).rejects.toMatchObject({ status: 401 })
    expect(auth.calls).not.toContain('unauthorized')
  })
})
