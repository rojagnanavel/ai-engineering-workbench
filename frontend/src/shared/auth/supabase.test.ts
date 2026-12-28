import type { AuthChangeEvent, AuthError, Session } from '@supabase/supabase-js'

import { createAuthClientFromEnv } from './config'
import { createSupabaseAuthClient, type SupabaseAuthApi } from './supabase'
import { AuthFailure } from './types'

type Listener = (event: AuthChangeEvent, session: Session | null) => void

function session(token = 'access-1'): Session {
  return {
    access_token: token,
    refresh_token: 'refresh',
    expires_in: 3600,
    token_type: 'bearer',
    user: { id: 'user-1', email: 'alice@example.com' },
  } as Session
}

function authError(code: string, message = 'raw supabase message', status = 400): AuthError {
  return { name: 'AuthApiError', code, message, status } as unknown as AuthError
}

/** A stand-in for supabase-js's auth API that records every call. */
function fakeApi() {
  let listener: Listener = () => {}
  const calls: { method: string; args: unknown }[] = []
  const result = { error: null as AuthError | null, session: null as Session | null }
  const api = {
    onAuthStateChange: (cb: Listener) => {
      listener = cb
      return { data: { subscription: { unsubscribe: () => {} } } }
    },
    getSession: async () => ({ data: { session: result.session }, error: null }),
    signInWithPassword: async (args: unknown) => {
      calls.push({ method: 'signInWithPassword', args })
      return { data: {}, error: result.error }
    },
    signUp: async (args: unknown) => {
      calls.push({ method: 'signUp', args })
      return { data: { session: result.session, user: null }, error: result.error }
    },
    signInWithOAuth: async (args: unknown) => {
      calls.push({ method: 'signInWithOAuth', args })
      return { data: {}, error: result.error }
    },
    signOut: async (args: unknown) => {
      calls.push({ method: 'signOut', args })
      return { error: null }
    },
  } as unknown as SupabaseAuthApi
  return { api, calls, result, emit: (e: AuthChangeEvent, s: Session | null) => listener(e, s) }
}

let logged: ReturnType<typeof vi.spyOn>

beforeEach(() => {
  window.history.replaceState(null, '', '/')
  logged = vi.spyOn(console, 'error').mockImplementation(() => {})
})

describe('session state', () => {
  it('starts loading, then follows supabase-js events', () => {
    const fake = fakeApi()
    const client = createSupabaseAuthClient(fake.api)
    const seen: string[] = []
    client.subscribe((s) => seen.push(s.status))
    fake.emit('INITIAL_SESSION', session())
    fake.emit('TOKEN_REFRESHED', session('access-2'))
    fake.emit('SIGNED_OUT', null)
    expect(seen).toEqual(['loading', 'signedIn', 'signedIn', 'signedOut'])
  })

  it('hands out the current access token from getSession (which refreshes it)', async () => {
    const fake = fakeApi()
    const client = createSupabaseAuthClient(fake.api)
    expect(await client.getAccessToken()).toBeNull()
    fake.result.session = session('fresh-token')
    expect(await client.getAccessToken()).toBe('fresh-token')
  })
})

describe('redirects', () => {
  it('removes the one-time ?code= from the address bar, keeping other parameters', () => {
    window.history.replaceState(null, '', '/?execution=abc&code=one-time-code')
    createSupabaseAuthClient(fakeApi().api)
    expect(window.location.search).toBe('?execution=abc')
  })

  it('turns a failed Google redirect into a notice, and cleans the URL', () => {
    window.history.replaceState(null, '', '/?error=access_denied&error_description=User+denied')
    const fake = fakeApi()
    const client = createSupabaseAuthClient(fake.api)
    fake.emit('INITIAL_SESSION', null)
    expect(client.getState()).toEqual({
      status: 'signedOut',
      notice: 'Sign-in did not complete. Please try again.',
    })
    expect(window.location.search).toBe('')
  })
})

describe('actions', () => {
  it('signs in with email and password', async () => {
    const fake = fakeApi()
    await createSupabaseAuthClient(fake.api).signInWithPassword('a@example.com', 'pw')
    expect(fake.calls).toEqual([
      { method: 'signInWithPassword', args: { email: 'a@example.com', password: 'pw' } },
    ])
  })

  it.each([
    ['invalid_credentials', 'Email or password is incorrect.'],
    ['email_not_confirmed', 'Please confirm your email first: check your inbox for the link.'],
    ['over_request_rate_limit', 'Too many attempts. Please wait a minute and try again.'],
    ['something_new', 'Sign-in failed. Please try again.'],
  ])('maps sign-in error %s to a fixed message, never the raw one', async (code, message) => {
    const fake = fakeApi()
    fake.result.error = authError(code)
    const attempt = createSupabaseAuthClient(fake.api).signInWithPassword('a@example.com', 'pw')
    await expect(attempt).rejects.toEqual(new AuthFailure(message))
  })

  it('sign-up asks for email confirmation when no session comes back', async () => {
    window.history.replaceState(null, '', '/some/path?execution=abc')
    const fake = fakeApi()
    expect(await createSupabaseAuthClient(fake.api).signUp('n@example.com', 'a long one')).toBe(
      'confirmEmail',
    )
    expect(fake.calls[0]).toEqual({
      method: 'signUp',
      args: {
        email: 'n@example.com',
        password: 'a long one',
        options: { emailRedirectTo: 'http://localhost:3000/some/path' },
      },
    })
  })

  it('sign-up reports a weak password usefully', async () => {
    const fake = fakeApi()
    fake.result.error = authError('weak_password')
    await expect(createSupabaseAuthClient(fake.api).signUp('n@example.com', 'x')).rejects.toThrow(
      /stronger password/,
    )
  })

  it.each([
    ['no response', { name: 'AuthRetryableFetchError', status: 0 }],
    ['a gateway timeout', { name: 'AuthRetryableFetchError', status: 504 }],
    ['a server error', { name: 'AuthApiError', code: 'unexpected_failure', status: 500 }],
  ])('blames the service, not the user, for %s', async (_, error) => {
    const fake = fakeApi()
    fake.result.error = error as unknown as AuthError
    await expect(
      createSupabaseAuthClient(fake.api).signUp('n@example.com', 'a long one'),
    ).rejects.toThrow("The sign-in service isn't responding. Please try again in a minute.")
  })

  it('logs why it failed, without the email, password or raw message', async () => {
    const fake = fakeApi()
    fake.result.error = authError('something_new', 'n@example.com is not allowed', 422)
    await expect(
      createSupabaseAuthClient(fake.api).signUp('n@example.com', 'a long one'),
    ).rejects.toThrow('Could not create the account. Please try again.')
    expect(logged.mock.calls).toEqual([
      [
        'auth_failed',
        { action: 'signUp', name: 'AuthApiError', code: 'something_new', status: 422 },
      ],
    ])
  })

  it('Google sign-in returns to the current page, without query parameters', async () => {
    window.history.replaceState(null, '', '/?execution=abc')
    const fake = fakeApi()
    await createSupabaseAuthClient(fake.api).signInWithGoogle()
    expect(fake.calls[0]).toEqual({
      method: 'signInWithOAuth',
      args: { provider: 'google', options: { redirectTo: 'http://localhost:3000/' } },
    })
  })

  it('signs out this browser only', async () => {
    const fake = fakeApi()
    const client = createSupabaseAuthClient(fake.api)
    fake.emit('INITIAL_SESSION', session())
    await client.signOut()
    expect(fake.calls).toEqual([{ method: 'signOut', args: { scope: 'local' } }])
    expect(client.getState().status).toBe('signedOut')
  })

  it('a rejected token signs out locally with a notice, once', async () => {
    const fake = fakeApi()
    const client = createSupabaseAuthClient(fake.api)
    fake.emit('INITIAL_SESSION', session())
    await client.handleUnauthorized()
    await client.handleUnauthorized() // already signed out: nothing more to do
    expect(fake.calls).toEqual([{ method: 'signOut', args: { scope: 'local' } }])
    expect(client.getState()).toEqual({
      status: 'signedOut',
      notice: 'Your session has ended. Please sign in again.',
    })
  })
})

describe('configuration', () => {
  const env = (values: Record<string, string>) => values as unknown as ImportMetaEnv

  it('defaults to dev auth', () => {
    expect(createAuthClientFromEnv(env({})).mode).toBe('dev')
  })

  it.each([
    [undefined, false],
    ['false', false],
    ['true', true],
  ])('offers Google only when explicitly enabled (%s)', (flag, expected) => {
    const client = createAuthClientFromEnv(
      env({
        VITE_AUTH_MODE: 'supabase',
        VITE_SUPABASE_URL: 'https://x.supabase.co',
        VITE_SUPABASE_PUBLISHABLE_KEY: 'publishable',
        ...(flag ? { VITE_AUTH_GOOGLE_ENABLED: flag } : {}),
      }),
    )
    expect(client.googleEnabled).toBe(expected)
  })

  it('refuses an unknown mode', () => {
    expect(() => createAuthClientFromEnv(env({ VITE_AUTH_MODE: 'none' }))).toThrow(/VITE_AUTH_MODE/)
  })

  it('refuses supabase mode without the project URL and publishable key', () => {
    expect(() =>
      createAuthClientFromEnv(
        env({ VITE_AUTH_MODE: 'supabase', VITE_SUPABASE_URL: 'https://x.supabase.co' }),
      ),
    ).toThrow(/VITE_SUPABASE_PUBLISHABLE_KEY/)
  })
})
