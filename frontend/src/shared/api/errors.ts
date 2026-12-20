/**
 * Mirrors the backend error envelope (TDD §6):
 *   { "error": { "code", "message", "details", "request_id" } }
 *
 * Components branch on `code` (stable), show `message` (safe for users),
 * and can display `requestId` so a user's bug report can be traced in the logs.
 */
export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly details: unknown
  readonly requestId: string | null

  constructor(params: {
    status: number
    code: string
    message: string
    details?: unknown
    requestId?: string | null
  }) {
    super(params.message)
    this.name = 'ApiError'
    this.status = params.status
    this.code = params.code
    this.details = params.details ?? null
    this.requestId = params.requestId ?? null
  }
}

interface ErrorEnvelope {
  error: { code: string; message: string; details?: unknown; request_id?: string | null }
}

export function isErrorEnvelope(value: unknown): value is ErrorEnvelope {
  if (typeof value !== 'object' || value === null || !('error' in value)) return false
  const error = (value as { error: unknown }).error
  return (
    typeof error === 'object' &&
    error !== null &&
    typeof (error as { code?: unknown }).code === 'string' &&
    typeof (error as { message?: unknown }).message === 'string'
  )
}
