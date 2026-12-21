import { request } from '@playwright/test'

/** Fail fast, with a clear message, if the backend isn't up. */
export default async function globalSetup(): Promise<void> {
  const apiUrl = process.env.VITE_API_PROXY_TARGET ?? 'http://localhost:8000'
  const context = await request.newContext({ baseURL: apiUrl })
  try {
    const ready = await context.get('/health/ready', { timeout: 5_000 }).catch(() => null)
    if (!ready?.ok()) {
      throw new Error(
        `The API at ${apiUrl} is not ready. Start the stack first: docker compose up -d --build`,
      )
    }
  } finally {
    await context.dispose()
  }
}
