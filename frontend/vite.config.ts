/// <reference types="vitest/config" />
import react from '@vitejs/plugin-react'
import { defineConfig, loadEnv, type Plugin } from 'vite'

import { contentSecurityPolicy, pageHeaders } from './src/security/csp.ts'

const CHARSET = '<meta charset="UTF-8" />'

/**
 * Writes the policy into the built index.html, so it applies whoever serves the
 * files. Build only: the dev server's hot reloading relies on inline scripts.
 */
function cspMetaTag(csp: string): Plugin {
  return {
    name: 'csp-meta-tag',
    apply: 'build',
    transformIndexHtml(html) {
      if (!html.includes(CHARSET))
        throw new Error('index.html: no charset tag to put the CSP after')
      // Before every script and stylesheet: a policy only covers what follows it.
      return html.replace(
        CHARSET,
        `${CHARSET}\n    <meta http-equiv="Content-Security-Policy" content="${csp}" />`,
      )
    },
  }
}

// https://vite.dev/config/
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  // Where the dev server forwards API calls. Change it if the backend runs on
  // another port, e.g. VITE_API_PROXY_TARGET=http://localhost:8001 pnpm dev
  const apiTarget = env.VITE_API_PROXY_TARGET ?? 'http://localhost:8000'

  const csp = contentSecurityPolicy({
    connectTo: [
      env.VITE_API_BASE_URL,
      env.VITE_AUTH_MODE === 'supabase' ? env.VITE_SUPABASE_URL : undefined,
    ],
  })

  return {
    plugins: [react(), cspMetaTag(csp)],
    preview: { headers: pageHeaders(csp) },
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
