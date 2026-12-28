import type { AuthClient, AuthState } from './types'
import { AuthFailure } from './types'

/**
 * VITE_AUTH_MODE=dev (the default): always "signed in" as the backend's fixed
 * development identity (ADR-012). The token is VITE_DEV_AUTH_TOKEN, which Vite
 * embeds in the bundle, so it must only ever be the dev token; the backend
 * refuses dev auth in production anyway.
 */
export function createDevAuthClient(): AuthClient {
  const state: AuthState = {
    status: 'signedIn',
    user: { id: 'dev-user', email: null },
  }
  const unavailable = () => Promise.reject(new AuthFailure('Sign-in is disabled in dev mode.'))
  return {
    mode: 'dev',
    googleEnabled: false,
    getState: () => state,
    subscribe: (listener) => {
      listener(state)
      return () => {}
    },
    // Read at call time, so tests can stub it.
    getAccessToken: () => Promise.resolve(import.meta.env.VITE_DEV_AUTH_TOKEN || null),
    signInWithPassword: unavailable,
    signUp: unavailable,
    signInWithGoogle: unavailable,
    signOut: () => Promise.resolve(),
    // A 401 in dev mode means a token mismatch; there is no session to drop.
    handleUnauthorized: () => Promise.resolve(),
  }
}
