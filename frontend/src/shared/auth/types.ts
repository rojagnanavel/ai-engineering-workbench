/**
 * The authentication seam (ADR-005, ADR-012). The app talks to an AuthClient;
 * only src/shared/auth/supabase.ts knows Supabase exists.
 */

export interface AuthUser {
  id: string
  email: string | null
}

export type AuthState =
  | { status: 'loading' }
  | { status: 'signedOut'; notice?: string }
  | { status: 'signedIn'; user: AuthUser }

/** After sign-up: signed in straight away, or waiting for the email link. */
export type SignUpResult = 'signedIn' | 'confirmEmail'

export interface AuthClient {
  readonly mode: 'dev' | 'supabase'
  /** Whether to offer Google. Off in the MVP (ADR-005): it needs setup in Google Cloud. */
  readonly googleEnabled: boolean
  getState(): AuthState
  /** Called on every change, including token refreshes for the same user. */
  subscribe(listener: (state: AuthState) => void): () => void
  /** A currently valid access token, refreshed first if it has expired. */
  getAccessToken(): Promise<string | null>
  signInWithPassword(email: string, password: string): Promise<void>
  signUp(email: string, password: string): Promise<SignUpResult>
  /** Redirects the browser to Google; returns only if starting that fails. */
  signInWithGoogle(): Promise<void>
  signOut(): Promise<void>
  /** The API rejected our token (401): drop the session on this device. */
  handleUnauthorized(): Promise<void>
}

/** A sign-in problem with a message that is safe and useful to show the user. */
export class AuthFailure extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'AuthFailure'
  }
}
