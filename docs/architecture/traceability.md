# PRD → design → implementation traceability

This corrects the TDD §12 traceability list, whose FR numbers predate the current
PRD (review finding C1). Update the "Implemented in" column as steps land.

| PRD | Requirement | Design (TDD § / ADR) | Implemented in |
|---|---|---|---|
| FR-01 | Account access | §9, ADR-005, ADR-012, ADR-015 | 1.6 (boundary), 2.1 (user mapping), 4.5 (Supabase JWT verification), 4.6 (frontend sign-in: email/password; Google left out of the MVP, ADR-005), 4.8 (CSP, access tests on every route, [security review](security-review.md)), M4 |
| FR-02 | Provider credentials | §9, ADR-006, ADR-017 | 2.1 (one-per-provider constraint), 4.2 (atomic replace, per-connection lock), 4.3 (check before save, invalid replacement keeps old key, /providers API), 4.7 (provider keys page, e2e), M4 |
| FR-03 | Credential protection | §9, ADR-006, ADR-016 | 4.1 (envelope encryption, context binding, rotation), 4.2 (encrypted storage, append-only audit, reads omit key material), 4.3 (log redaction, no-store, canary test), 4.4 (worker decrypts only the run owner's key, before submission), 4.7 (provider keys page, e2e), 4.8 (CSP, access tests on every route, [security review](security-review.md)), M4 |
| FR-04 | Model selection (≤5, configurable) | §3, ADR-003, ADR-012 | 2.2 (catalogue + list API), 3.3 (selection limit, done) |
| FR-05 | Per-model settings | §2, §3 | 3.3 (capability validation, explicit defaults, done); settings controls in the UI: M6 |
| FR-06 | Concurrent execution | §7, ADR-004 | 3.4 (done), 3.7 (shown side by side) |
| FR-07 | Progressive results / streaming | §2, §7, ADR-002, ADR-009, ADR-014 | 3.1 (adapter stream contract), 3.4 (worker streams + coalesced deltas, done), 3.6 (SSE + NOTIFY + resume, done), 3.7 (side-by-side live UI, refresh resume, done) |
| FR-08 | Partial failure | §2, §7 | 3.1 (normalised errors, mock mid-stream failure), 3.4 (per-run isolation, timeout, recovery, done) |
| FR-09 | Cancellation | §7 | M7 (basic cancel: to schedule) |
| FR-10 | Comparison | §6 | M6 |
| FR-11 | Persistence | §4, §5, ADR-010, ADR-013, ADR-014, ADR-015 | 2.3 (schema, event sequencing), 2.4 (owner-scoped repository), 3.3, 3.5 (read endpoints, single-snapshot detail) |
| FR-12 | Rerun | §4, ADR-011 | M6 |
| FR-13 | History search/filter/sort | §6, ADR-013 | M6 |
| FR-14 | Testability | §2, §10 | every step; E2E 3.8 (Playwright on the real stack, in CI, done) |
