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
