import { createClient, type AuthError, type Session } from '@supabase/supabase-js'

import type { AuthClient, AuthState, SignUpResult } from './types'
import { AuthFailure } from './types'

/** The parts of supabase-js's auth API we use; tests pass a fake. */
export type SupabaseAuthApi = Pick<
  ReturnType<typeof createClient>['auth'],
  | 'getSession'
  | 'onAuthStateChange'
  | 'signInWithPassword'
  | 'signUp'
  | 'signInWithOAuth'
  | 'signOut'
>

export const SESSION_STORAGE_KEY = 'workbench-auth'

export function createSupabaseAuthApi(url: string, publishableKey: string): SupabaseAuthApi {
  return createClient(url, publishableKey, {
    auth: {
      // PKCE: the OAuth redirect carries a one-time code, not the tokens themselves.
      flowType: 'pkce',
      // ADR-016: the session lives in localStorage, protected by CSP (step 4.8)
      // and short-lived access tokens.
      persistSession: true,
      storageKey: SESSION_STORAGE_KEY,
      autoRefreshToken: true,
      detectSessionInUrl: true,
    },
  }).auth
}

/** Where Supabase sends the browser back to after Google or an email link. */
function returnUrl(): string {
  return window.location.origin + window.location.pathname
}

/**
 * Removes auth parameters (?code=, ?error=...) from the address bar once
 * handled, so they aren't bookmarked, shared or replayed on refresh. Returns
 * the provider's error description, if the redirect carried one.
 */
export function takeRedirectError(): string | null {
  const url = new URL(window.location.href)
  const hash = new URLSearchParams(url.hash.slice(1))
  const description =
    url.searchParams.get('error_description') ?? hash.get('error_description') ?? null
  const authParams = ['code', 'error', 'error_code', 'error_description', 'state']
  const had = authParams.some((p) => url.searchParams.has(p)) || hash.has('error')
  if (had) {
    authParams.forEach((p) => url.searchParams.delete(p))
    if (hash.has('error')) url.hash = ''
    window.history.replaceState(window.history.state, '', url)
  }
  return description
}

function stateFrom(session: Session | null): AuthState {
  if (!session) return { status: 'signedOut' }
  return { status: 'signedIn', user: { id: session.user.id, email: session.user.email ?? null } }
}

/**
 * Supabase's own messages can reveal whether an account exists, and change
 * between versions. Users see one of a few fixed messages instead.
 */
export function friendlyError(error: AuthError, action: 'signIn' | 'signUp' | 'google'): string {
  if (
    error.status === 429 ||
    error.code === 'over_request_rate_limit' ||
    error.code === 'over_email_send_rate_limit'
  ) {
    return 'Too many attempts. Please wait a minute and try again.'
  }
  // No answer, or the service itself failed: not something the user typed.
  if (error.name === 'AuthRetryableFetchError' || (error.status ?? 0) >= 500) {
    return "The sign-in service isn't responding. Please try again in a minute."
  }
  switch (error.code) {
    case 'invalid_credentials':
      return 'Email or password is incorrect.'
    case 'email_not_confirmed':
      return 'Please confirm your email first: check your inbox for the link.'
    case 'weak_password':
      return 'Choose a stronger password: at least 8 characters, not a common one.'
    case 'email_address_invalid':
    case 'email_address_not_authorized':
      return "We can't send email to that address. Please use a different one."
    case 'signup_disabled':
      return 'New accounts are not being accepted right now.'
    case 'provider_disabled':
      return 'Google sign-in is not enabled for this workbench.'
  }
  if (action === 'signUp') return 'Could not create the account. Please try again.'
  if (action === 'google') return 'Could not start Google sign-in. Please try again.'
  return 'Sign-in failed. Please try again.'
}

/**
 * The user sees a fixed message, so the real reason goes to the browser
 * console for diagnosis: only the code and status. Supabase's message can
 * contain the email address, so it is left out.
 */
function failure(error: AuthError, action: 'signIn' | 'signUp' | 'google'): AuthFailure {
  console.error('auth_failed', {
    action,
    name: error.name,
    code: error.code ?? null,
    status: error.status ?? null,
  })
  return new AuthFailure(friendlyError(error, action))
}

export function createSupabaseAuthClient(
  auth: SupabaseAuthApi,
  { googleEnabled = false }: { googleEnabled?: boolean } = {},
): AuthClient {
  let state: AuthState = { status: 'loading' }
  const listeners = new Set<(s: AuthState) => void>()
  const redirectError = takeRedirectError()

  function set(next: AuthState) {
    state = next
    listeners.forEach((listener) => listener(state))
  }

  // Fires INITIAL_SESSION once supabase-js has loaded the stored session (and
  // exchanged a ?code= from a Google redirect), then on every sign-in,
  // sign-out and token refresh.
  auth.onAuthStateChange((event, session) => {
    const next = stateFrom(session)
    if (event === 'INITIAL_SESSION' && next.status === 'signedOut' && redirectError) {
      set({ status: 'signedOut', notice: 'Sign-in did not complete. Please try again.' })
      return
    }
    set(next)
  })

  return {
    mode: 'supabase',
    googleEnabled,
    getState: () => state,
    subscribe(listener) {
      listeners.add(listener)
      listener(state)
      return () => listeners.delete(listener)
    },
    async getAccessToken() {
      // getSession() refreshes an expired access token before returning it.
      const { data } = await auth.getSession()
      return data.session?.access_token ?? null
    },
    async signInWithPassword(email, password) {
      const { error } = await auth.signInWithPassword({ email, password })
      if (error) throw failure(error, 'signIn')
    },
    async signUp(email, password): Promise<SignUpResult> {
      const { data, error } = await auth.signUp({
        email,
        password,
        options: { emailRedirectTo: returnUrl() },
      })
      if (error) throw failure(error, 'signUp')
      // No session: Supabase sent a confirmation email. It answers the same way
      // for an address that already has an account, so nobody can probe which
      // emails are registered.
      return data.session ? 'signedIn' : 'confirmEmail'
    },
    async signInWithGoogle() {
      const { error } = await auth.signInWithOAuth({
        provider: 'google',
        options: { redirectTo: returnUrl() },
      })
      if (error) throw failure(error, 'google')
    },
    async signOut() {
      // 'local': sign out this browser only; other devices stay signed in.
      await auth.signOut({ scope: 'local' })
      set({ status: 'signedOut' })
    },
    async handleUnauthorized() {
      if (state.status !== 'signedIn') return
      await auth.signOut({ scope: 'local' })
      set({ status: 'signedOut', notice: 'Your session has ended. Please sign in again.' })
    },
  }
}
