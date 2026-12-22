import { QueryClientProvider } from '@tanstack/react-query'
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'

import { App } from './app/App'
import { createQueryClient } from './app/queryClient'
import { AuthProvider } from './shared/auth/AuthProvider'
import { createAuthClientFromEnv } from './shared/auth/config'
import './index.css'

const rootElement = document.getElementById('root')
if (!rootElement) throw new Error('Missing #root element in index.html')

// Created once, before rendering: a misconfigured VITE_AUTH_MODE fails loudly here.
const authClient = createAuthClientFromEnv()

createRoot(rootElement).render(
  <StrictMode>
    <QueryClientProvider client={createQueryClient()}>
      <AuthProvider client={authClient}>
        <App />
      </AuthProvider>
    </QueryClientProvider>
  </StrictMode>,
)
