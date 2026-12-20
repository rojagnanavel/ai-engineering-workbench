import { getJson } from '../../shared/api/client'

// Mirrors the backend's LiveResponse / ReadyResponse (backend/app/api/health.py).
export interface LiveResponse {
  status: 'ok'
}

export type CheckStatus = 'ok' | 'unavailable'

export interface ReadyResponse {
  status: 'ready' | 'not_ready'
  checks: Record<string, CheckStatus>
}

export const getLiveness = (signal?: AbortSignal) =>
  getJson<LiveResponse>('/health/live', signal ? { signal } : {})

// 503 is the documented "not ready" answer, not a failure of the request.
export const getReadiness = (signal?: AbortSignal) =>
  getJson<ReadyResponse>('/health/ready', { acceptStatuses: [503], ...(signal ? { signal } : {}) })
