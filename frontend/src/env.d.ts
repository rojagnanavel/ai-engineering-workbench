interface ImportMetaEnv {
  /**
   * Origin of the backend API, e.g. "https://api.example.com".
   * Empty (the default) means same origin: in development the Vite proxy
   * forwards /api and /health to FastAPI.
   */
  readonly VITE_API_BASE_URL?: string
  /** "dev" (default): fixed dev identity (ADR-012). "supabase": real sign-in (ADR-005). */
  readonly VITE_AUTH_MODE?: string
  /** Development only: the backend's DEV_AUTH_TOKEN (see src/shared/auth/dev.ts). */
  readonly VITE_DEV_AUTH_TOKEN?: string
  /** VITE_AUTH_MODE=supabase: the project URL, e.g. https://<ref>.supabase.co. Public. */
  readonly VITE_SUPABASE_URL?: string
  /** VITE_AUTH_MODE=supabase: "true" shows "Continue with Google". Off by default. */
  readonly VITE_AUTH_GOOGLE_ENABLED?: string
  /**
   * VITE_AUTH_MODE=supabase: the project's publishable (anon) key. Designed to
   * ship in browsers; data access is still enforced by our backend. Never the
   * secret/service_role key.
   */
  readonly VITE_SUPABASE_PUBLISHABLE_KEY?: string
}

interface ImportMeta {
  readonly env: ImportMetaEnv
}
