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
