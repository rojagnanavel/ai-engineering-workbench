import { deleteResource, getJson, putJson } from '../../shared/api/client'

// Mirrors backend/app/api/providers.py. No response ever contains a key: only
// key_hint, its last four characters.
export interface ProviderConnection {
  status: 'active' | 'invalid'
  key_hint: string | null
  validated_at: string
  created_at: string
  updated_at: string
}

export interface ProviderInfo {
  provider: string
  display_name: string
  key_required: boolean
  connection: ProviderConnection | null
}

export const PROVIDERS_QUERY_KEY = ['providers'] as const

const connectionPath = (provider: string) =>
  `/api/v1/providers/${encodeURIComponent(provider)}/connection`

export const listProviders = (signal?: AbortSignal) =>
  getJson<{ providers: ProviderInfo[] }>('/api/v1/providers', signal ? { signal } : {})

export const saveProviderKey = (provider: string, apiKey: string) =>
  putJson<{ connection: ProviderConnection; replaced: boolean }>(connectionPath(provider), {
    api_key: apiKey,
  })

export const removeProviderKey = (provider: string) => deleteResource(connectionPath(provider))
