# ADR-016 — Browser session storage for sign-in

- **Status:** Accepted (2026-12-21, Milestone 4 planning). Implemented in steps 4.6 and 4.8.
- **Related requirements:** FR-01, FR-03; TDD §9; ADR-005 ("review localStorage in M4")

## Context
TDD §9 says to "avoid persistent browser storage where practical" for bearer tokens, and
also to "follow the managed provider's recommended secure session pattern". The Supabase
JS SDK keeps its session (a short-lived access token plus a refresh token) in
`localStorage` by default. Anything in `localStorage` can be read by script running on the
page, so an XSS bug could steal a session.

## Options
1. **`localStorage` (SDK default)**: the session survives new tabs and restarts. Theft
   through XSS is possible until the refresh token is revoked.
2. **`sessionStorage`**: cleared when the tab closes, so less is exposed, but the user signs
   in again in every new tab.
3. **Memory only, or an httpOnly-cookie backend-for-frontend**: the strongest option, but it
   needs either a sign-in on every reload or a server-side session layer, plus CSRF protection.
   That is more than the individual-developer MVP needs.

## Decision
Option 1, with compensating controls:
- a strict Content Security Policy (no inline or third-party scripts) plus secure headers (step 4.8)
- short access-token lifetimes and refresh-token rotation (Supabase project settings, checked in 4.8)
- the frontend never renders model output or prompts as HTML (TDD §9: untrusted data)
- **provider API keys are never in browser storage under any option** (FR-03)

## Consequences
- Accepted risk: an XSS flaw could steal a sign-in session (not provider keys). The CSP is
  the main defence, so weakening it needs a new ADR.
- Moving later to option 3 changes only `getAccessToken()` and the sign-in module.

## Implementation notes (step 4.6, 2026-12-22)
- supabase-js with `flowType: 'pkce'`, `persistSession` in `localStorage` under the key
  `workbench-auth`, automatic token refresh. Google returns a one-time `?code=`, never tokens
  in the URL; the code and any OAuth error parameters are removed from the address bar.
- The app only sees an `AuthClient` interface (`frontend/src/shared/auth/`); only
  `supabase.ts` imports supabase-js. `VITE_AUTH_MODE=dev` (default) needs no project, so unit
  tests, CI and e2e are unaffected.
- Every API request asks for the token at send time (`getSession()` refreshes an expired one).
  A 401 to a request that carried a token signs this browser out (`scope: 'local'`) with a
  notice. A 503 `auth_unavailable` does not.
- Signing out, or a different user signing in, clears the query cache, so no user ever sees
  another's cached data.
- Supabase's own error text is never shown: a few fixed messages, so sign-in and sign-up don't
  reveal whether an email is registered.
- The live check showed that a fixed message alone hides *why* sign-in failed. The error's code
  and status (never the message, which can contain the email) now go to the browser console,
  and "the service isn't responding" has its own message.
- Checked live on 2026-12-22 with a hosted Supabase project (ES256): sign-up with email
  confirmation, the backend accepting the real token, and a run saved under
  the new user. **Google sign-in is not set up or
  tested yet** (before 4.8).
- The e2e suite uses the dev identity, so it needs a backend with `AUTH_MODE=dev`.

## Implementation notes (step 4.8, 2026-12-26)
- The policy is defined once in `frontend/src/security/csp.ts`. The build writes it into
  `index.html`, so no host can forget it; `vite preview` also sends it as a header with
  `frame-ancestors`, which only works there. Production hosting must send the same headers.
- Scripts, styles and images only from our own origin; connections only to our origin, plus the
  API and Supabase origins set at build time; Trusted Types on. No `unsafe-*`, wildcard or
  third-party source.
- The dev server (`pnpm dev`) has no policy, because hot reloading needs inline scripts. The e2e
  suite tests the built app.
- Testing note: Playwright exempts code run directly in `evaluate()` from the eval rule and
  reports blocked requests as sent, so the tests attack from a timer and use a real second server.
