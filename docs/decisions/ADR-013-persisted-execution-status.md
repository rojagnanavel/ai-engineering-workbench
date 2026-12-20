# ADR-013 — Denormalised execution status

- **Status:** Accepted (2026-12-20, decision D5). Refines TDD §4 and §7 "derive aggregate status".
- **Related requirements:** FR-13 (filter history by status), FR-08

## Context
The TDD prefers to derive execution status from child runs, to avoid contradiction.
FR-13 requires filtering and sorting history by status. Deriving status on every
history query means aggregate subqueries over model runs.

## Decision
- Store `executions.status` and update it **in the same transaction** as every model-run
  state transition, using one pure function `derive_execution_status(run_states)`.
- An invariant test, plus a reaper-time consistency check, asserts that the stored
  status equals the derived status.

## Consequences
- History filtering is a simple indexed column lookup.
- The TDD's anti-contradiction goal is kept by making the derivation function the only writer.
