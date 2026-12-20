# ADR-007 — Execution-time snapshots

- **Status:** Accepted (TDD §11)
- **Related requirements:** FR-11, FR-12, reproducibility NFRs

## Decision
Snapshot the effective prompt, settings, model identity and pricing version on each
execution and model run. Catalogue changes never rewrite history.

## Consequences
- More storage and explicit versioning.
- Historical comparisons and cost estimates stay interpretable.
