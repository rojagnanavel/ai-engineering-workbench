import { setupServer } from 'msw/node'

/**
 * Mock Service Worker intercepts real `fetch` calls at the network boundary,
 * so tests exercise the actual API client (URLs, status handling, envelope
 * parsing) rather than a mocked function. Each test declares its handlers.
 */
export const server = setupServer()
