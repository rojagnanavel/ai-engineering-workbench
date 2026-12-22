import { useState } from 'react'

import { useAuth } from '../../shared/auth/context'

export function UserMenu() {
  const { client, state } = useAuth()
  const [pending, setPending] = useState(false)
  if (state.status !== 'signedIn') return null
  if (client.mode === 'dev') {
    return <p className="user-menu muted">Development sign-in</p>
  }
  return (
    <div className="user-menu">
      <span>{state.user.email ?? 'Signed in'}</span>
      <button
        type="button"
        className="link-button"
        disabled={pending}
        onClick={() => {
          setPending(true)
          void client.signOut().finally(() => setPending(false))
        }}
      >
        Sign out
      </button>
    </div>
  )
}
