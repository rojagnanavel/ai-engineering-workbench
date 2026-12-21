/**
 * Where the API access token comes from. The single seam for authentication.
 *
 * Milestone 3: the development token that the backend accepts under
 * AUTH_MODE=dev (ADR-012), read from VITE_DEV_AUTH_TOKEN at build time.
 * Vite embeds VITE_* values in the bundle, so this must only ever be a dev
 * token; production builds don't set it, and the backend refuses dev auth in
 * production anyway.
 *
 * Milestone 4 replaces the body of this function with the Supabase session's
 * access token. Nothing else in the app changes.
 */
export function getAccessToken(): string | null {
  return import.meta.env.VITE_DEV_AUTH_TOKEN || null
}
