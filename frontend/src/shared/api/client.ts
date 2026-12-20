import { ApiError, isErrorEnvelope } from './errors'

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL ?? ''

// A gateway status *without* our error envelope means a proxy answered because
// it couldn't reach the API. FastAPI itself never produces these without an envelope.
const GATEWAY_STATUSES = new Set([502, 503, 504])

function apiUnreachable(status: number, requestId: string | null = null): ApiError {
  return new ApiError({
    status,
    code: 'api_unreachable',
    message: 'Could not reach the API. Is the backend running?',
    requestId,
  })
}

export interface RequestOptions {
  signal?: AbortSignal
  /**
   * Non-2xx statuses that are valid answers rather than errors.
   * Example: /health/ready answers 503 with a normal body when the database is down.
   */
  acceptStatuses?: readonly number[]
}

/**
 * The one place the frontend talks HTTP to the backend.
 *
 * Every failure becomes an ApiError, so callers handle a single error type:
 * - backend error envelope -> its code, message and request_id
 * - no response at all, or a gateway error without our envelope (502/503/504
 *   from Vite's proxy or a production reverse proxy) -> code "api_unreachable"
 * - any other non-JSON error -> code "http_error"
 *
 * Note: response bodies are typed by the caller, not validated at runtime. The
 * backend is our own, with typed DTOs. Add schema validation here if that changes.
 */
export async function getJson<T>(path: string, options: RequestOptions = {}): Promise<T> {
  let response: Response
  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      headers: { Accept: 'application/json' },
      ...(options.signal ? { signal: options.signal } : {}),
    })
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error
    throw apiUnreachable(0)
  }

  const body: unknown = await response.json().catch(() => null)
  if (response.ok || options.acceptStatuses?.includes(response.status)) {
    return body as T
  }

  const headerRequestId = response.headers.get('X-Request-ID')
  if (isErrorEnvelope(body)) {
    throw new ApiError({
      status: response.status,
      code: body.error.code,
      message: body.error.message,
      details: body.error.details,
      requestId: body.error.request_id ?? headerRequestId,
    })
  }
  if (GATEWAY_STATUSES.has(response.status)) throw apiUnreachable(response.status, headerRequestId)
  throw new ApiError({
    status: response.status,
    code: 'http_error',
    message: `Request failed with status ${response.status}.`,
    requestId: headerRequestId,
  })
}
