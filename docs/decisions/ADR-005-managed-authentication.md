# ADR-005 — Managed authentication (Supabase Auth)

- **Status:** Accepted as the MVP selection. Verify project configuration during M4.
- **Related requirements:** FR-01, FR-03

## Context
The PRD requires Google and email/password sign-in without custom password management.

## Decision
Supabase Auth. FastAPI verifies JWTs (JWKS signature, issuer, audience, expiry)
and owns authorisation. A replaceable `AuthVerifier` boundary keeps vendor code
out of business modules.

## Consequences
- Depends on managed-auth configuration.
- The Supabase JS SDK's default `localStorage` session storage must be reviewed in M4.
- Before M4, a dev-only verifier stands in (ADR-012).

## Milestone 4 notes (2026-12-21)
- Development uses a **hosted Supabase project** (free tier) that the developer creates.
  Dev auth (ADR-012) stays the default for local work, tests and CI.
- Browser session storage was reviewed: see ADR-016.

## Implementation notes (step 4.5, 2026-12-21)
- `SupabaseJwtVerifier` (`app/core/auth/supabase.py`, PyJWT) checks every access token locally:
  size limit, header, **ES256/RS256 only** (HS256 and `none` refused, so no shared secret lives in
  the backend and the token can't choose the algorithm), signature against the JWKS key its `kid`
  names (the key's algorithm must match the header), then `iss`, `aud`, `exp`, `iat`, `sub`, all
  required, with 30 s clock leeway. Anonymous sessions (`is_anonymous`) are refused (FR-01).
- JWKS from `{SUPABASE_URL}/auth/v1/.well-known/jwks.json`: cached 10 min, refetched early for
  an unknown `kid` (key rotation), at most once per 30 s cooldown, with concurrent requests
  sharing one fetch. Entries that aren't public asymmetric signing keys (`oct`, private keys,
  `use: enc`, malformed) are skipped, never trusted.
- A Supabase outage doesn't sign anyone out: cached keys keep working. If no keys were ever
  loaded, requests get a retryable **503 `auth_unavailable`** (Retry-After), not a 401.
- `AUTH_MODE=supabase` requires `SUPABASE_URL` (https; http only for localhost). The backend
  needs no Supabase anon or service key.
- Tests sign tokens with generated keys and serve the JWKS in memory; CI needs no project.
- **Project requirement:** the Supabase project must use asymmetric JWT signing keys.

## Scope change (2026-12-28): Google sign-in left out of the MVP
Decided by the project owner, to finish the MVP sooner. The PRD (FR-01) asks for Google as well
as email/password, so this is a deliberate gap. The code stays, tested but never tried with a
real Google account, and the button is hidden unless `VITE_AUTH_GOOGLE_ENABLED=true`. To add it
later: create an OAuth client in Google Cloud, enable Google in Supabase, set the flag, and check
it live. No code change is expected.
