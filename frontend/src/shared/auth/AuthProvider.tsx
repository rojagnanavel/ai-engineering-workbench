import { useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState, type ReactNode } from 'react'

import { AuthContext } from './context'
import { setAuthClient } from './token'
import type { AuthClient, AuthState } from './types'

export function AuthProvider({ client, children }: { client: AuthClient; children: ReactNode }) {
  const queryClient = useQueryClient()
  // Registered during render, not in an effect: React runs children's effects
  // before their parent's, so the children's first requests would otherwise go
  // out before this client was registered, with no token or the wrong one.
  // Idempotent, so repeated renders (and StrictMode) are harmless.
  setAuthClient(client)
  const [state, setState] = useState<AuthState>(client.getState)
  const userId = useRef<string | null>(null)

  useEffect(() => {
    return client.subscribe((next) => {
      const nextUser = next.status === 'signedIn' ? next.user.id : null
      // Another user (or nobody) must never see the previous user's cached data.
      if (next.status !== 'loading' && nextUser !== userId.current) {
        if (userId.current !== null) queryClient.clear()
        userId.current = nextUser
      }
      setState(next)
    })
  }, [client, queryClient])

  return <AuthContext value={{ client, state }}>{children}</AuthContext>
}
