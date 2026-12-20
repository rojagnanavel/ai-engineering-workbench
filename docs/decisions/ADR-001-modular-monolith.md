# ADR-001 — Modular monolith

- **Status:** Accepted (TDD §11, 2026-12-17)
- **Related requirements:** maintainability, progressive MVP delivery, FR-06/07

## Context
The MVP needs clear module boundaries without the overhead of a distributed system.

## Options
1. Microservices
2. Modular monolith

## Decision
One backend codebase with explicit domain/application/infrastructure boundaries.
The API and worker run as **separate process types** from the same package.

## Consequences
- Simpler deployment and local development.
- Boundaries are not enforced by the network, so they must be enforced in code
  (import-linter in CI, from step 1.7).
