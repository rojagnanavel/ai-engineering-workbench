/// <reference types="vitest/config" />
import react from '@vitejs/plugin-react'
import { defineConfig, loadEnv } from 'vite'

// https://vite.dev/config/
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  // Where the dev server forwards API calls. Change it if the backend runs on
  // another port, e.g. VITE_API_PROXY_TARGET=http://localhost:8001 pnpm dev
  const apiTarget = env.VITE_API_PROXY_TARGET ?? 'http://localhost:8000'

  return {
    plugins: [react()],
    server: {
      port: 5173,
      strictPort: true, // CORS_ALLOWED_ORIGINS expects exactly this origin
      // In development the browser talks only to Vite (same origin), and Vite
      // forwards these paths to FastAPI. No CORS involved, and the code calls
      // relative URLs exactly as it will behind a production reverse proxy.
      proxy: {
        '/api': { target: apiTarget, changeOrigin: true },
        '/health': { target: apiTarget, changeOrigin: true },
      },
    },
    test: {
      // Vitest runs unit/component tests only; e2e/ is Playwright's.
      include: ['src/**/*.test.{ts,tsx}'],
      environment: 'jsdom',
      globals: true,
      setupFiles: ['./src/test/setup.ts'],
      css: false,
      restoreMocks: true,
    },
  }
})
