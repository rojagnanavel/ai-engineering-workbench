# ADR-003 — Curated model catalogue

- **Status:** Accepted (TDD §11)
- **Related requirements:** FR-04, FR-05, cost estimation

## Context
Provider model-list endpoints do not give complete, trustworthy capability and pricing metadata.

## Decision
The backend owns a curated catalogue of explicitly supported models. Capabilities
and pricing are maintained manually. Automated sync is deferred.

## Consequences
- A controlled supported set.
- Needs a documented review and update process. Seed format: see ADR-012.
