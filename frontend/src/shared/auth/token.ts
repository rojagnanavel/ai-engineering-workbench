import { createDevAuthClient } from './dev'
import type { AuthClient } from './types'

/**
 * The active AuthClient, as seen by the API client. The single seam between
 * HTTP and authentication: the API layer asks for a token and reports 401s;
 * it never knows how sign-in works.
 *
 * Defaults to dev auth, so code and tests that never register a client
 * (e.g. API client unit tests) behave as before.
 */
let current: AuthClient = createDevAuthClient()

export function setAuthClient(client: AuthClient): void {
  current = client
}

export function getAccessToken(): Promise<string | null> {
  return current.getAccessToken()
}

/** The API answered 401 to a request that carried a token. */
export function reportUnauthorized(): void {
  void current.handleUnauthorized()
}
