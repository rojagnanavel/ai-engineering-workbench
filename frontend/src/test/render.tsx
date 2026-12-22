import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render } from '@testing-library/react'
import type { ReactElement } from 'react'

import { AuthProvider } from '../shared/auth/AuthProvider'
import { createDevAuthClient } from '../shared/auth/dev'
import type { AuthClient } from '../shared/auth/types'

/**
 * Render with a fresh QueryClient per test (no cache leaks between tests, no
 * retries) and an auth client: dev auth unless the test passes its own.
 */
export function renderWithProviders(
  ui: ReactElement,
  { auth = createDevAuthClient() }: { auth?: AuthClient } = {},
) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const result = render(
    <QueryClientProvider client={client}>
      <AuthProvider client={auth}>{ui}</AuthProvider>
    </QueryClientProvider>,
  )
  return { ...result, queryClient: client }
}
