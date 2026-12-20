import { QueryClient } from '@tanstack/react-query'

import { ApiError } from '../shared/api/errors'

/**
 * Server state (anything that comes from the API) lives in TanStack Query: it
 * handles caching, deduplication, polling and retries. Local UI state stays in
 * React state. That split keeps a hand-rolled global store out of the project.
 */
export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 5_000,
        // Retry network blips and server errors once; never retry 4xx, which
        // won't change without user action.
        retry: (failureCount, error) =>
          failureCount < 1 &&
          !(error instanceof ApiError && error.status >= 400 && error.status < 500),
      },
    },
  })
}
