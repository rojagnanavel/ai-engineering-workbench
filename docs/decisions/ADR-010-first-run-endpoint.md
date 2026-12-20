# ADR-010 — Atomic, idempotent first run

- **Status:** Accepted (2026-12-20, decision D2). Amends TDD §6 route semantics.
- **Related requirements:** FR-11 (record created at execution start), reliability NFR
  (idempotent execution creation)

## Context
TDD §4 says the experiment is created automatically when the first execution starts.
TDD §6 has two calls: `POST /experiments` then `POST /experiments/{id}/executions`.
The idempotency key protects only the second call, so a double-click on the
first run could create two experiments.

## Decision
- `POST /api/v1/experiments` with `"run": true` and an `Idempotency-Key` header
  creates the Experiment, its first Execution, all queued ModelRuns and the initial
  events in **one transaction**.
- `POST /api/v1/experiments/{id}/executions` (also idempotent) is used for reruns (ADR-011).
- `POST /experiments` with `"run": false` remains available if the UI later needs drafts.
- Idempotency keys are scoped to the user and stored as a unique column on `executions`.
  A replayed key with the same payload returns the original response. A replayed key
  with a different payload returns `409 Conflict`.

## Consequences
- One round trip for the most common action, with no orphan or duplicate experiments.
- The idempotency guarantee covers creation only. Provider calls are not exactly-once (TDD §7).
