import { createDevAuthClient } from './dev'
import { createSupabaseAuthApi, createSupabaseAuthClient } from './supabase'
import type { AuthClient } from './types'

/**
 * Chosen at build time. "dev" (the default) needs no Supabase project, so
 * local work, unit tests, CI and the e2e suite never depend on one.
 */
export function createAuthClientFromEnv(env: ImportMetaEnv = import.meta.env): AuthClient {
  const mode = env.VITE_AUTH_MODE || 'dev'
  if (mode === 'dev') return createDevAuthClient()
  if (mode !== 'supabase')
    throw new Error(`VITE_AUTH_MODE must be "dev" or "supabase", not "${mode}"`)
  const url = env.VITE_SUPABASE_URL
  const key = env.VITE_SUPABASE_PUBLISHABLE_KEY
  if (!url || !key) {
    throw new Error(
      'VITE_AUTH_MODE=supabase needs VITE_SUPABASE_URL and VITE_SUPABASE_PUBLISHABLE_KEY',
    )
  }
  return createSupabaseAuthClient(createSupabaseAuthApi(url, key), {
    googleEnabled: env.VITE_AUTH_GOOGLE_ENABLED === 'true',
  })
}
