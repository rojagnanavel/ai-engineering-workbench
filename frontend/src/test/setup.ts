import '@testing-library/jest-dom/vitest'
import { cleanup } from '@testing-library/react'

import { server } from './server'

// 'error': a request (MSW v3: "frame") without a handler fails the test, so no test can
// accidentally depend on a real backend.
beforeAll(() => server.listen({ onUnhandledFrame: 'error' }))
afterEach(() => {
  server.resetHandlers()
  cleanup()
})
afterAll(() => server.close())
