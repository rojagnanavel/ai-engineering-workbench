import { useState, type FormEvent } from 'react'

import { useAuth } from '../../shared/auth/context'
import { AuthFailure } from '../../shared/auth/types'

type Mode = 'signIn' | 'signUp'

/** Email/password sign-in, plus Google where enabled (FR-01). Shown only when signed out. */
export function SignInPage({ notice }: { notice?: string | undefined }) {
  const { client } = useAuth()
  const [mode, setMode] = useState<Mode>('signIn')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [confirmSentTo, setConfirmSentTo] = useState<string | null>(null)

  async function run(action: () => Promise<void>) {
    setPending(true)
    setError(null)
    try {
      await action()
    } catch (caught) {
      setError(
        caught instanceof AuthFailure ? caught.message : 'Something went wrong. Please try again.',
      )
    } finally {
      setPending(false)
    }
  }

  function onSubmit(event: FormEvent) {
    event.preventDefault()
    void run(async () => {
      if (mode === 'signIn') {
        await client.signInWithPassword(email.trim(), password)
        return
      }
      const result = await client.signUp(email.trim(), password)
      if (result === 'confirmEmail') {
        setConfirmSentTo(email.trim())
        setPassword('')
      }
    })
  }

  function switchMode(next: Mode) {
    setMode(next)
    setError(null)
    setConfirmSentTo(null)
  }

  if (confirmSentTo) {
    return (
      <section className="card auth-card" aria-labelledby="auth-heading">
        <h2 id="auth-heading">Check your email</h2>
        <p>
          If <strong>{confirmSentTo}</strong> can be registered, we've sent a confirmation link to
          it. Open the link to finish creating your account.
        </p>
        <button type="button" className="link-button" onClick={() => switchMode('signIn')}>
          Back to sign in
        </button>
      </section>
    )
  }

  const signingUp = mode === 'signUp'
  return (
    <section className="card auth-card" aria-labelledby="auth-heading">
      <h2 id="auth-heading">{signingUp ? 'Create your account' : 'Sign in'}</h2>
      {notice && !error && <p className="notice">{notice}</p>}

      {client.googleEnabled && (
        <>
          <button
            type="button"
            className="google-button"
            disabled={pending}
            onClick={() => void run(() => client.signInWithGoogle())}
          >
            Continue with Google
          </button>
          <p className="divider" aria-hidden="true">
            or
          </p>
        </>
      )}

      <form onSubmit={onSubmit} className="auth-form">
        <label>
          Email
          <input
            type="email"
            name="email"
            autoComplete="email"
            required
            value={email}
            onChange={(e) => setEmail(e.target.value)}
          />
        </label>
        <label>
          Password
          <input
            type="password"
            name="password"
            autoComplete={signingUp ? 'new-password' : 'current-password'}
            required
            minLength={signingUp ? 8 : undefined}
            maxLength={72}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </label>
        {signingUp && <p className="hint">At least 8 characters.</p>}
        {error && (
          <p role="alert" className="error-text">
            {error}
          </p>
        )}
        <button type="submit" disabled={pending}>
          {pending ? 'Please wait…' : signingUp ? 'Create account' : 'Sign in'}
        </button>
      </form>

      <p className="switch-mode">
        {signingUp ? 'Already have an account?' : 'New here?'}{' '}
        <button
          type="button"
          className="link-button"
          onClick={() => switchMode(signingUp ? 'signIn' : 'signUp')}
        >
          {signingUp ? 'Sign in' : 'Create an account'}
        </button>
      </p>
    </section>
  )
}
