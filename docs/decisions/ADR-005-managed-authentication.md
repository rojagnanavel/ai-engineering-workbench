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
