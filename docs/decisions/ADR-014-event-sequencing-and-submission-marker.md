# ADR-014 — Event sequencing and provider-submission marker

- **Status:** Accepted (2026-12-20, Phase 0 review: gaps 2, 3, 5)
- **Related requirements:** FR-07, FR-08, reliability NFRs (recovery, no blind resubmission)

## Context
1. Several workers write events for the same execution at the same time. A global
   auto-increment cursor is unsafe: id 12 can commit and be read before id 11 commits,
   and a reader that has already advanced past 11 never sees it.
2. TDD §7 requeues only work "known not to have reached the provider", but no field records that.
3. The schema had no home for idempotency keys.

## Decision
- `executions.event_seq` is a counter. Each event insert runs
  `UPDATE executions SET event_seq = event_seq + 1 ... RETURNING event_seq` in the
  same transaction, which serialises event writers per execution. Contention is
  negligible at ≤5 runs.
- `model_runs.submitted_at` is committed **before** the provider call. On lease expiry,
  the reaper requeues only runs with `submitted_at IS NULL`. Runs that were submitted
  and interrupted become `FAILED` with code `outcome_uncertain`, which keeps the
  5-state client contract.
- `executions.idempotency_key`, unique per user (ADR-010).

## Consequences
- Gap-free, commit-ordered sequences, so SSE replay can't skip events.
- One extra write per run. Never double-bills a run because of a worker crash.

## Implementation notes (step 2.3, 2026-12-20)
- `executions.event_seq` plus `append_event()` (`repositories/events.py`): an
  `UPDATE ... RETURNING` on the execution row, then the insert, in the caller's transaction.
  Tests prove 20 concurrent appends yield exactly 1..20, and that a second writer blocks
  until the first commits.
- `execution_events` uses primary key `(execution_id, sequence)` instead of a separate UUID
  `id` (TDD §5 listed both). The sequence is the SSE event ID, and replay is a range scan on
  the primary key, so a UUID would only add an unused index.
- `model_runs.submitted_at`, `lease_owner`, `lease_expires_at` and `attempt_count` exist.
  The claim and reaper logic that uses them is step 3.4.
- `executions.idempotency_key` is unique per `user_id`, and `request_fingerprint` (SHA-256 of
  the canonical request body) supports ADR-010's "same key, different body → 409".
- Ownership is a schema property: composite FKs tie an execution's `user_id` to its
  experiment's owner, and an event's run to the same execution.
- Deliberately not yet added: cost columns (M6, with pricing), cancellation request
  columns (FR-09, with cancel), and `experiments.deleted_at` (the retention policy is still open;
  deletion is hard and cascades).

## Implementation notes (step 3.4, 2026-12-21)
- Claim: `SELECT … FOR UPDATE SKIP LOCKED LIMIT 1` on the partial queued index, then
  `running` + lease + `attempt_count += 1` + `model_run.started` in one transaction
  (`SqlRunQueue.claim`). A test holds a lock on the oldest run and proves a second claim takes
  the next one instead of waiting; without `SKIP LOCKED` it blocks and the test fails.
- `submitted_at` is committed in its own transaction **before** the adapter is called.
- Every later write by the worker is `UPDATE … WHERE id AND lease_owner = me AND status =
  'running'`. If no row matches, the lease was lost: the worker stops and writes nothing
  (`LeaseLostError`), so a late worker can't overwrite what the reaper decided.
- Heartbeat every `lease/3` (default lease 30 s), so a slow first token is not mistaken for a
  crash. Transient heartbeat errors are logged and retried.
- Reaper (`reap_expired`, every `lease/2` per worker, `SKIP LOCKED` so workers share it):
  not submitted and attempts remaining → `queued` again (`model_run.queued`
  `{"requeued": true}`); submitted → `failed` / `outcome_uncertain`, never resent; attempts
  exhausted (`RUN_MAX_ATTEMPTS`, default 3) → `failed` / `attempts_exhausted`.
- Lock order is always the run row, then the execution row (via `append_event`), so sibling runs
  finishing at the same moment can't deadlock. Each terminal transition recomputes
  `executions.status` (ADR-013) and emits `execution.completed` once.
