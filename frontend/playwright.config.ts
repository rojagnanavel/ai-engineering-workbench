import { defineConfig, devices } from '@playwright/test'

import { E2E_AUTH_TOKEN } from './e2e/env.ts'

/**
 * End-to-end tests: a real browser against the real stack (Milestone 3 acceptance).
 *
 * The backend (Postgres, migrations, API, worker) must already be running,
 * e.g. `docker compose up -d --build`. Playwright then builds the frontend and
 * serves the production bundle with `vite preview`, which forwards /api to the
 * API exactly like the dev server does.
 *
 *   pnpm e2e                 # headless
 *   pnpm e2e --headed        # watch it
 *   pnpm e2e --ui            # step through, with time travel
 */
const PORT = 4173
const isCI = Boolean(process.env.CI)

export default defineConfig({
  testDir: './e2e',
  globalSetup: './e2e/global-setup.ts',
  // One shared backend and a single worker pool: run specs one at a time so
  // they can't slow each other down and turn timing checks flaky.
  workers: 1,
  fullyParallel: false,
  // A flaky end-to-end test is a bug to fix, not to hide behind a retry.
  retries: 0,
  forbidOnly: isCI,
  timeout: 60_000,
  expect: { timeout: 15_000 },
  reporter: isCI ? [['github'], ['html', { open: 'never' }]] : [['list']],
  use: {
    baseURL: `http://localhost:${PORT}`,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
  webServer: {
    command: `pnpm build && pnpm preview --port ${PORT} --strictPort`,
    url: `http://localhost:${PORT}`,
    reuseExistingServer: !isCI,
    timeout: 120_000,
    env: { VITE_DEV_AUTH_TOKEN: E2E_AUTH_TOKEN },
  },
})
