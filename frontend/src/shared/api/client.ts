import { getAccessToken, reportUnauthorized } from '../auth/token'
import { ApiError, isErrorEnvelope } from './errors'

export const API_BASE_URL = import.meta.env.VITE_API_BASE_URL ?? ''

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
  /** Extra request headers, e.g. Idempotency-Key. */
  headers?: Record<string, string>
}

/** Accept + Authorization (when signed in), plus any extra headers. */
export async function apiHeaders(
  extra: Record<string, string> = {},
): Promise<Record<string, string>> {
  const token = await getAccessToken()
  return {
    Accept: 'application/json',
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
    ...extra,
  }
}

/** The ApiError for a response that failed: envelope, gateway or plain HTTP error. */
export function errorFromResponse(response: Response, body: unknown): ApiError {
  const headerRequestId = response.headers.get('X-Request-ID')
  if (isErrorEnvelope(body)) {
    return new ApiError({
      status: response.status,
      code: body.error.code,
      message: body.error.message,
      details: body.error.details,
      requestId: body.error.request_id ?? headerRequestId,
    })
  }
  if (GATEWAY_STATUSES.has(response.status)) return apiUnreachable(response.status, headerRequestId)
  return new ApiError({
    status: response.status,
    code: 'http_error',
    message: `Request failed with status ${response.status}.`,
    requestId: headerRequestId,
  })
}

/**
 * fetch(), with any network failure (not an abort) turned into "api_unreachable".
 * A 401 to a request that carried a token means the session is no longer valid,
 * so the auth layer is told (it signs the user out on this device).
 */
export async function apiFetch(path: string, init: RequestInit): Promise<Response> {
  let response: Response
  try {
    response = await fetch(`${API_BASE_URL}${path}`, init)
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error
    throw apiUnreachable(0)
  }
  if (response.status === 401 && new Headers(init.headers).has('Authorization')) {
    reportUnauthorized()
  }
  return response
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
  return requestJson<T>('GET', path, undefined, options)
}

export async function postJson<T>(
  path: string,
  payload: unknown,
  options: RequestOptions = {},
): Promise<T> {
  return requestJson<T>('POST', path, payload, options)
}

export async function putJson<T>(
  path: string,
  payload: unknown,
  options: RequestOptions = {},
): Promise<T> {
  return requestJson<T>('PUT', path, payload, options)
}

/** For endpoints that answer 204 No Content. */
export async function deleteResource(path: string, options: RequestOptions = {}): Promise<void> {
  await requestJson<null>('DELETE', path, undefined, options)
}

async function requestJson<T>(
  method: 'GET' | 'POST' | 'PUT' | 'DELETE',
  path: string,
  payload: unknown,
  options: RequestOptions,
): Promise<T> {
  const headers = await apiHeaders(options.headers)
  if (payload !== undefined) headers['Content-Type'] = 'application/json'
  const response = await apiFetch(path, {
    method,
    headers,
    ...(payload !== undefined ? { body: JSON.stringify(payload) } : {}),
    ...(options.signal ? { signal: options.signal } : {}),
  })
  const body: unknown = await response.json().catch(() => null)
  if (response.ok || options.acceptStatuses?.includes(response.status)) {
    return body as T
  }
  throw errorFromResponse(response, body)
}
