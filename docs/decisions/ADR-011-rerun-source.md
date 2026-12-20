# ADR-011 — Rerun source and configuration write-back

- **Status:** Accepted (2026-12-20, decision D3)
- **Related requirements:** FR-12, FR-05, reproducibility NFR

## Context
The PRD (FR-12) says a rerun uses the *original* prompt and configuration, lets the
user modify settings, and allows a subset of models. The TDD says a rerun uses the
experiment's *latest* config, which `PATCH` can change. It was unclear what
"original" means and whether overrides write back.

## Decision
- The rerun request carries `source_execution_id`, an optional model subset and optional
  per-model setting overrides.
- The server starts from that execution's **immutable snapshot**, applies the overrides,
  and revalidates against the current catalogue lifecycle and the user's current
  provider connection. Retired or inaccessible models are reported per model and
  never silently substituted.
- The resulting effective configuration is **written back** to the experiment's
  config, so "latest config" always equals the newest execution's inputs.
- The new execution records `source_execution_id` for lineage.

## Consequences
- "Rerun this exact thing" is always possible, from any past execution.
- The experiment config is a convenience pointer, not a second source of truth.
