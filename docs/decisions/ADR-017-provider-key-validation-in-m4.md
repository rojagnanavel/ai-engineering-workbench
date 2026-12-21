# ADR-017 — Check real provider keys in Milestone 4

- **Status:** Accepted (2026-12-21, Milestone 4 planning). Implemented in step 4.3.
- **Related requirements:** FR-02; TDD §2, §9; ADR-002

## Context
FR-02 requires a new or replacement key to be validated before it is stored, and it belongs
to Milestone 4. The OpenAI, Anthropic and Google generation adapters arrive in Milestone 5.

## Decision
Milestone 4 implements only `validate_credential` (already in the adapter contract) for the
three providers. Each check is one read-only, non-billable call, such as listing models, made
with the provider's native SDK (ADR-002). Generation (`stream`, `generate`) stays in M5.
The mock provider gets deterministic "valid" and "invalid" test keys, so CI never calls a
real provider.

## Consequences
- A key saved in M4 has really been checked.
- The validation calls are covered by the controlled, opt-in live tests (TDD §10); CI uses
  fakes at the SDK boundary.
- M5 extends these adapter classes instead of creating them.
