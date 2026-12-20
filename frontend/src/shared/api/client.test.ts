import { http, HttpResponse } from 'msw'

import { server } from '../../test/server'
import { getJson } from './client'
import { ApiError } from './errors'

describe('getJson', () => {
  it('returns the parsed body on success', async () => {
    server.use(http.get('/api/thing', () => HttpResponse.json({ value: 42 })))
    await expect(getJson<{ value: number }>('/api/thing')).resolves.toEqual({ value: 42 })
  })

  it('turns the backend error envelope into an ApiError with code and request id', async () => {
    server.use(
      http.get('/api/thing', () =>
        HttpResponse.json(
          {
            error: {
              code: 'not_found',
              message: 'The requested resource was not found.',
              details: null,
              request_id: 'req-123',
            },
          },
          { status: 404 },
        ),
      ),
    )
    const error = await getJson('/api/thing').catch((e: unknown) => e)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({
      status: 404,
      code: 'not_found',
      message: 'The requested resource was not found.',
      requestId: 'req-123',
    })
  })

  it('handles a non-JSON error response without inventing a code', async () => {
    server.use(
      http.get(
        '/api/thing',
        () =>
          new HttpResponse('<html>oops</html>', {
            status: 500,
            headers: { 'X-Request-ID': 'req-plain' },
          }),
      ),
    )
    await expect(getJson('/api/thing')).rejects.toMatchObject({
      status: 500,
      code: 'http_error',
      requestId: 'req-plain',
    })
  })

  it.each([502, 503, 504])(
    'treats a proxy gateway error (%i, no envelope) as the API being unreachable',
    async (status) => {
      // Found during live testing: with the API stopped, Vite's proxy answers 502.
      server.use(http.get('/api/thing', () => new HttpResponse('Bad Gateway', { status })))
      await expect(getJson('/api/thing')).rejects.toMatchObject({ status, code: 'api_unreachable' })
    },
  )

  it('reports no response at all as api_unreachable', async () => {
    server.use(http.get('/api/thing', () => HttpResponse.error()))
    await expect(getJson('/api/thing')).rejects.toMatchObject({
      status: 0,
      code: 'api_unreachable',
    })
  })

  it('treats explicitly accepted non-2xx statuses as answers, not errors', async () => {
    server.use(
      http.get('/api/thing', () => HttpResponse.json({ status: 'not_ready' }, { status: 503 })),
    )
    await expect(getJson('/api/thing', { acceptStatuses: [503] })).resolves.toEqual({
      status: 'not_ready',
    })
  })
})
