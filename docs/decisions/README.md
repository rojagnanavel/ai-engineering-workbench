# Architecture Decision Records

ADR-001 to ADR-008 mirror TDD §11 (Notion). ADR-009 to ADR-014 come from the Phase 0
review on 2026-12-20, which resolved contradictions between approved TDD sections.
ADR-016 and ADR-017 come from Milestone 4 planning on 2026-12-21.

| ADR | Title | Status |
|---|---|---|
| [001](ADR-001-modular-monolith.md) | Modular monolith | Accepted |
| [002](ADR-002-native-provider-adapters.md) | Native provider adapters | Accepted |
| [003](ADR-003-curated-model-catalogue.md) | Curated model catalogue | Accepted |
| [004](ADR-004-execution-dispatch-and-progress.md) | Execution dispatch and progress | Accepted |
| [005](ADR-005-managed-authentication.md) | Managed authentication (Supabase) | Accepted |
| [006](ADR-006-provider-credential-encryption.md) | Provider credential encryption | Accepted; KMS deferred |
| [007](ADR-007-execution-time-snapshots.md) | Execution-time snapshots | Accepted |
| [008](ADR-008-hosting-and-region.md) | Hosting and region | Deferred |
| [009](ADR-009-delta-delivery.md) | Delta delivery: coalesced persisted events + NOTIFY | Accepted |
| [010](ADR-010-first-run-endpoint.md) | Atomic, idempotent first run | Accepted |
| [011](ADR-011-rerun-source.md) | Rerun source and write-back | Accepted |
| [012](ADR-012-dev-identity-mock-provider-catalogue-seed.md) | Dev identity, mock provider, catalogue seed | Accepted |
| [013](ADR-013-persisted-execution-status.md) | Denormalised execution status | Accepted |
| [014](ADR-014-event-sequencing-and-submission-marker.md) | Event sequencing and submission marker | Accepted |
| [015](ADR-015-persistence-conventions.md) | Persistence conventions (UUIDv7, text+CHECK, users vs principals) | Accepted |
| [016](ADR-016-browser-session-storage.md) | Browser session storage for sign-in | Accepted |
| [017](ADR-017-provider-key-validation-in-m4.md) | Check real provider keys in Milestone 4 | Accepted |

## Template

```
# ADR-NNN — Title
- Status: Proposed | Accepted | Deferred | Superseded by ADR-XXX
- Related requirements:
## Context
## Options
## Decision
## Consequences
```

ADR-009 to ADR-014 should also be copied back into the TDD in Notion, so the two stay in sync.
