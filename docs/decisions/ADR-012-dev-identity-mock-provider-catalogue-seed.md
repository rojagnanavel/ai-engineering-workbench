# ADR-012 — Dev-only identity, mock provider and catalogue seed

- **Status:** Accepted (2026-12-20, decision D4)
- **Related requirements:** FR-01, FR-14, TDD §10 (mock provider by default)

## Context
The first vertical slice (M3) needs a "signed-in developer", but real sign-in arrives
in M4. The provider enum (`openai | anthropic | google`) has no place for the
deterministic mock models M3 needs. TDD §10 says to seed curated catalogue metadata
but doesn't define a format.

## Decision
- **`DevAuthVerifier`** implements the same `AuthVerifier` protocol as the future Supabase
  verifier. It maps a static dev token to a fixed local subject. It is enabled by `AUTH_MODE=dev`.
- **`mock` provider** is added to the provider enum, with a deterministic adapter (scripted
  latency, streaming, usage and failures).
- **Production guard:** settings validation **refuses to start** when
  `APP_ENV=production` and either `AUTH_MODE=dev` is set or mock models are enabled.
  A test asserts this.
- **Catalogue seed:** a versioned `backend/catalogue/models.yaml` is loaded by an
  idempotent seed command. Mock entries are flagged `environments: [development, test]`.
  Seed data is kept out of migrations, so catalogue edits don't need schema migrations.

## Consequences
- M1–M3 exercise the real authorisation path (`current_user` dependency, ownership checks);
  only identity *verification* is stubbed.
- Fail-closed misconfiguration: a forgotten dev flag stops the deploy rather than shipping.

## Implementation notes (step 1.6, 2026-12-20)
- Boundary: `app/core/auth/` with `Principal`, the `AuthVerifier` protocol and
  `InvalidCredentialsError`. Routes depend on `CurrentPrincipal` (`app/api/deps.py`).
- `DevAuthVerifier` compares tokens in constant time and refuses construction when
  `APP_ENV=production`, a second guard behind the settings validator.
- `build_auth_verifier` runs in `create_app`, before serving traffic.
  `AUTH_MODE=supabase` raises `NotImplementedError` until M4, so **production cannot
  start until real verification exists**. This is deliberate: fail closed.
- Every authentication failure returns the same 401 envelope (`code: unauthenticated`,
  `WWW-Authenticate: Bearer`). The rejection reason is logged server-side; the token never is.

## Implementation notes (step 2.2, 2026-12-20)
- Seed file: `backend/catalogue/models.yaml` (format `version: 1`), validated by Pydantic
  with `extra="forbid"` before any database access. YAML is read with `safe_load` only.
- `MOCK_PROVIDER_ENABLED` (default **false**) gates mock models twice: at seed time and in
  `GET /api/v1/models`. Settings refuse it when `APP_ENV=production`.
- The seed is idempotent and runs in one transaction behind a PostgreSQL advisory lock, so
  concurrent deploys don't conflict. It reports inserted, updated, unchanged and skipped models.
- Entries are never deleted: the seed refuses to run if a database model is missing from the
  file. Retire it with `status: retired` instead.
- Real-provider entries require `capabilities_verified_at`. Only mock models are seeded until
  Milestone 5, when adapters verify real model IDs and limits.
- The compose `migrate` service runs `alembic upgrade head && python -m app.seed_catalogue`.
