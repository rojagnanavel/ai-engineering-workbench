import type { AuthClient, AuthState, AuthUser, SignUpResult } from '../shared/auth/types'

export const ALICE: AuthUser = { id: 'user-alice', email: 'alice@example.com' }

/** A controllable AuthClient for component tests: no Supabase involved. */
export class FakeAuthClient implements AuthClient {
  readonly mode = 'supabase' as const
  googleEnabled = false
  state: AuthState
  token: string | null = 'alice-access-token'
  signInImpl: (email: string, password: string) => Promise<void> = async () => {
    this.set({ status: 'signedIn', user: ALICE })
  }
  signUpResult: SignUpResult = 'confirmEmail'
  calls: string[] = []
  private listeners = new Set<(s: AuthState) => void>()

  constructor(initial: AuthState = { status: 'signedOut' }) {
    this.state = initial
  }

  set(next: AuthState) {
    this.state = next
    this.listeners.forEach((l) => l(next))
  }

  getState = () => this.state
  subscribe = (listener: (s: AuthState) => void) => {
    this.listeners.add(listener)
    listener(this.state)
    return () => {
      this.listeners.delete(listener)
    }
  }
  getAccessToken = async () => (this.state.status === 'signedIn' ? this.token : null)
  signInWithPassword = async (email: string, password: string) => {
    this.calls.push(`signIn:${email}`)
    await this.signInImpl(email, password)
  }
  signUp = async (email: string) => {
    this.calls.push(`signUp:${email}`)
    return this.signUpResult
  }
  signInWithGoogle = async () => {
    this.calls.push('google')
  }
  signOut = async () => {
    this.calls.push('signOut')
    this.set({ status: 'signedOut' })
  }
  handleUnauthorized = async () => {
    this.calls.push('unauthorized')
    if (this.state.status === 'signedIn') {
      this.set({ status: 'signedOut', notice: 'Your session has ended. Please sign in again.' })
    }
  }
}
