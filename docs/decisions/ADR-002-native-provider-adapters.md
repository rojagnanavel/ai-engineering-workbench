# ADR-002 — Native provider adapters

- **Status:** Accepted (TDD §11)
- **Related requirements:** FR-04, FR-05, FR-07, FR-10

## Context
Providers differ in parameters, streaming, usage reporting and errors.

## Options
1. One aggregator abstraction (third-party)
2. Official SDKs behind application-owned adapters

## Decision
Direct official SDK integrations for OpenAI, Anthropic and Google behind a Python
`Protocol`. SDK types never leave the adapter.

## Consequences
- Preserves provider-specific features and diagnostics.
- Each adapter needs maintenance and must pass a shared contract test suite.
