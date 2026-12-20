interface ImportMetaEnv {
  /**
   * Origin of the backend API, e.g. "https://api.example.com".
   * Empty (the default) means same origin: in development the Vite proxy
   * forwards /api and /health to FastAPI.
   */
  readonly VITE_API_BASE_URL?: string
}

interface ImportMeta {
  readonly env: ImportMetaEnv
}
