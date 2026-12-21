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

## Implementation notes (step 3.3, 2026-12-20)
- Use case: `app/application/start_experiment.py`. It depends only on ports (`ExperimentRepository`,
  `ExecutionStore`, `CatalogueLookup`, `Transaction`), and an import-linter contract keeps
  `app.application` free of FastAPI and SQLAlchemy.
- Idempotency: a transaction-scoped advisory lock on `(owner, key)`, then a lookup, then the
  write. Concurrent requests with the same key serialise; different keys never wait on each
  other. With the lock removed in a test, 4 of 5 simultaneous submits failed with 500s (unique
  violation); with it, all 5 return the same execution.
- A replay returns the original status (201) and body, plus `Idempotent-Replayed: true`. The
  same key with a different body returns `409 idempotency_key_reused`. The fingerprint is SHA-256
  of the canonical JSON of the validated body, so key order and whitespace don't matter.
- `run=true` without `Idempotency-Key` returns `400`. `run=false` saves a draft and needs no key.
- Validation reports **every** problem at once, per model, as `422 validation_failed` with
  `details: [{model_id, code, field, message}]`. Codes: `prompt_empty`, `prompt_too_long`,
  `model_count`, `model_duplicate`, `model_unknown`, `provider_unavailable`, `model_retired`,
  `parameter_unsupported`, `parameter_out_of_range`, `parameter_invalid`,
  `system_prompt_unsupported`. A deprecated model runs with a `model_deprecated` warning.
- Effective settings make catalogue defaults explicit. The run snapshot and the experiment config
  (ADR-011) store exactly what will be sent, so a rerun is reproducible even if a provider changes
  its defaults.
- `NOTIFY` after commit (ADR-009) is added with the SSE endpoint in step 3.6. Until then, workers
  find queued runs by polling.
- Limits: `MAX_MODELS_PER_EXECUTION` (default 5) and `MAX_PROMPT_CHARS` (default 50,000).
