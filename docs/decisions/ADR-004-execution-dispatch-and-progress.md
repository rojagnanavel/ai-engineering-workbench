# ADR-004 — Execution dispatch and progress

- **Status:** Accepted for MVP design (TDD §11). Delta delivery refined by ADR-009.
- **Related requirements:** FR-06, FR-07, FR-08, FR-09, FR-11

## Context
Model runs must be independent, durable and observable as they progress.

## Options
1. In-process request tasks
2. External broker + worker
3. PostgreSQL-backed worker claiming

## Decision
A separate worker process uses PostgreSQL as the durable queue and state store
(`FOR UPDATE SKIP LOCKED` plus leases). Progress reaches the browser through SSE
with event replay.

## Consequences
- No Redis or broker dependency at first.
- Queue health and lease recovery must be monitored.
