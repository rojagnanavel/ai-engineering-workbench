# AI Engineering Workbench

A developer workspace for systematic, observable and reproducible experiments
across AI model providers. Configure → run → inspect → compare → save → rerun.

> **Status:** Phase 1, Milestone 1 (repository and local foundation).
> No application code yet.

## Source documents

| Document | Role |
|---|---|
| Product Requirements Document (PRD) — Notion | Product source of truth: scope, FR-01…FR-14 |
| Technical Design Document (TDD) — Notion | Architecture, contracts, phase plan |
| [`docs/decisions/`](docs/decisions/) | Architecture Decision Records mirrored into the repo |

If code and a document disagree, the conflict is recorded and resolved. It is
not settled by changing one of them without saying so.

## Architecture at a glance

- **frontend/**: React + TypeScript + Vite. An untrusted client that never holds provider keys.
- **backend/**: Python + FastAPI modular monolith. One package, run as two
  process types:
  - **API**: HTTP commands and the Server-Sent Events (SSE) progress stream.
  - **worker**: claims queued model runs from PostgreSQL and calls providers.
- **PostgreSQL**: durable source of truth *and* the work queue (no Redis in the MVP).

See [ADR-001](docs/decisions/ADR-001-modular-monolith.md) and
[ADR-004](docs/decisions/ADR-004-execution-dispatch-and-progress.md).

## Repository layout

```
backend/     FastAPI API + worker (Python package)        — step 1.2
frontend/    React + TypeScript + Vite                    — step 1.5
e2e/         Playwright end-to-end tests                  — step 3.8
docs/
  architecture/   diagrams and design notes
  decisions/      ADRs
```

## Local development

_Filled in as each Milestone 1 step lands._

```bash
cp .env.example .env
```

## Engineering conventions

- **Secrets:** never committed. `.env` is git-ignored; `.env.example` holds placeholders only.
- **Providers:** the mock provider is the default. Live calls are opt-in and cost-bearing.
- **Dependency direction:** API → application → domain. Infrastructure implements
  domain interfaces. Domain and application never import FastAPI or provider SDKs.
- **Small steps:** each change is tested and traceable to a PRD requirement.
