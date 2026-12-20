import { screen, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'

import { renderWithProviders } from '../../test/render'
import { server } from '../../test/server'
import { SystemStatus } from './SystemStatus'

function rowValue(label: string) {
  const term = screen.getByText(label, { selector: 'dt' })
  return within(term.parentElement as HTMLElement).getByRole('definition')
}

describe('SystemStatus', () => {
  it('shows API running and database connected when everything is healthy', async () => {
    server.use(
      http.get('/health/live', () => HttpResponse.json({ status: 'ok' })),
      http.get('/health/ready', () =>
        HttpResponse.json({ status: 'ready', checks: { database: 'ok' } }),
      ),
    )
    renderWithProviders(<SystemStatus />)
    expect(await screen.findByText('Connected')).toBeInTheDocument()
    expect(rowValue('API')).toHaveTextContent('Running')
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('shows the database as unavailable when readiness reports 503', async () => {
    server.use(
      http.get('/health/live', () => HttpResponse.json({ status: 'ok' })),
      http.get('/health/ready', () =>
        HttpResponse.json(
          { status: 'not_ready', checks: { database: 'unavailable' } },
          { status: 503 },
        ),
      ),
    )
    renderWithProviders(<SystemStatus />)
    expect(await screen.findByText('Unavailable')).toBeInTheDocument()
    expect(rowValue('API')).toHaveTextContent('Running')
  })

  it('explains when the API itself is unreachable', async () => {
    server.use(
      http.get('/health/live', () => HttpResponse.error()),
      http.get('/health/ready', () => HttpResponse.error()),
    )
    renderWithProviders(<SystemStatus />)
    expect(await screen.findByRole('alert')).toHaveTextContent('Is the backend running?')
    expect(rowValue('API')).toHaveTextContent('Unreachable')
    expect(rowValue('Database')).toHaveTextContent('Unknown')
  })

  it('explains a proxy 502 (API container stopped) the same way', async () => {
    server.use(
      http.get('/health/live', () => new HttpResponse('Bad Gateway', { status: 502 })),
      http.get('/health/ready', () => new HttpResponse('Bad Gateway', { status: 502 })),
    )
    renderWithProviders(<SystemStatus />)
    expect(await screen.findByRole('alert')).toHaveTextContent('Is the backend running?')
    expect(rowValue('API')).toHaveTextContent('Unreachable')
  })

  it('shows the request id from an error envelope so failures can be traced', async () => {
    server.use(
      http.get('/health/live', () =>
        HttpResponse.json(
          {
            error: {
              code: 'internal_error',
              message: 'An unexpected error occurred.',
              details: null,
              request_id: 'abc123',
            },
          },
          { status: 500 },
        ),
      ),
      http.get('/health/ready', () =>
        HttpResponse.json({ status: 'ready', checks: { database: 'ok' } }),
      ),
    )
    renderWithProviders(<SystemStatus />)
    expect(await screen.findByRole('alert')).toHaveTextContent('request abc123')
  })
})
