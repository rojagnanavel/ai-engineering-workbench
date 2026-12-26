# AI Engineering Workbench

[![CI](https://github.com/rojagnanavel/ai-engineering-workbench/actions/workflows/ci.yml/badge.svg)](https://github.com/rojagnanavel/ai-engineering-workbench/actions/workflows/ci.yml)

A developer workspace for systematic, observable and reproducible experiments
across AI model providers. Configure → run → inspect → compare → save → rerun.

> **Status:** Phase 1, Milestone 1 (repository and local foundation).
> Milestone 3 complete. Milestone 4 (sign-in and provider keys) in progress. Steps 4.1–4.8 (Google sign-in still to be checked): envelope encryption for provider keys, encrypted storage with an append-only audit trail, the `/providers` API (key checked before it is saved, log redaction, per-user limit), runs that use the owner's stored key (starting a run checks the provider is connected), Supabase sign-in token verification (`AUTH_MODE=supabase`, asymmetric keys only), and sign-in in the frontend with Google or email/password (`VITE_AUTH_MODE=supabase`; dev mode stays the default), and a page to connect, replace and remove provider keys. M3 delivered the first mocked experiment end to end: start, worker execution, live SSE results side by side, refresh-safe UI, Playwright tests.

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
backend/     FastAPI API + worker (Python package)
frontend/    React + TypeScript + Vite
e2e/         Playwright end-to-end tests                  — step 3.8
docs/
  architecture/   diagrams and design notes
  decisions/      ADRs
```

## Local development

_Filled in as each Milestone 1 step lands._

Prerequisites:
- [uv](https://docs.astral.sh/uv/) (it installs and pins Python 3.13 from `backend/.python-version`)
- Node.js 24+ and [pnpm](https://pnpm.io/)
- Docker with Compose v2 (Docker Desktop or OrbStack on macOS); PostgreSQL **18+** is required (`uuidv7()`)

```bash
cp .env.example .env
docker compose up -d --build  # postgres -> migrate -> api (:8000) + worker
docker compose ps             # api "healthy", migrate "Exited (0)"
docker compose logs -f worker # JSON logs
```

Or run only the database in Docker and the backend on the host (faster reload):

```bash
docker compose up -d postgres
```

> The test database is created by `docker/postgres/init` only when the volume is
> first initialised. To start from scratch: `docker compose down -v` (deletes local data).

### Backend (`backend/`)

```bash
cd backend && uv sync                                              # install locked deps
uv run uvicorn --factory app.main:create_app --reload --port 8000  # API on :8000
uv run alembic upgrade head                                        # apply migrations
uv run python -m app.worker                                        # worker process
uv run pytest                                                      # all tests
uv run pytest -m "not integration"                                 # unit tests only, no DB
uv run ruff check . && uv run ruff format --check .                # lint + format
uv run mypy                                                        # strict type check
uv run lint-imports                                                # architecture contracts
uv run python -m app.seed_catalogue                                # load catalogue/models.yaml (idempotent)
uv run python -m app.generate_credential_key                       # dev master key for CREDENTIAL_MASTER_KEYS (.env)
```

- Probes: `GET /health/live` (process up, never touches the DB) and
  `GET /health/ready` (503 while PostgreSQL is unreachable). API docs at `/docs`
  (disabled in production).
- Integration tests use `TEST_DATABASE_URL` (must end in `_test`). If it's unreachable,
  they are **skipped** locally; with `REQUIRE_DB=1` (CI), they **fail** instead.
- New migration: `uv run alembic revision --autogenerate -m "..."`. Always review it before committing.

### Frontend (`frontend/`)

```bash
cd frontend && pnpm install
cp .env.example .env.development.local   # dev sign-in token (must match DEV_AUTH_TOKEN)
pnpm dev                 # http://localhost:5173 (needs the API on :8000)
pnpm test                # Vitest + Testing Library + MSW
pnpm lint                # oxlint (warnings fail)
pnpm typecheck           # strict TypeScript
pnpm format:check        # Prettier
pnpm build               # production bundle in dist/
```

- In development the browser calls `/api` and `/health` on Vite, which proxies them
  to FastAPI, so no CORS is involved. Point the proxy elsewhere with
  `VITE_API_PROXY_TARGET=http://localhost:8001 pnpm dev`.
- For a separately deployed frontend, build with `VITE_API_BASE_URL=https://api.example.com`.
- Tests mock the network with MSW and fail on any request without a handler,
  so they never depend on a running backend.

### End-to-end tests (`frontend/e2e/`, Playwright)

A real browser against the real stack: Postgres, migrations, API, worker, and the
production frontend bundle, using mock providers only.

```bash
docker compose up -d --build                  # the backend stack
cd frontend
pnpm exec playwright install chromium         # once
pnpm e2e                                      # headless; add --headed or --ui to watch
```

- Playwright builds the frontend and serves it with `vite preview` on :4173, which proxies
  `/api` like the dev server. The specs run one at a time, with no automatic retries,
  and keep a trace and a screenshot of any failure in `frontend/test-results/`.
- It covers the Milestone 3 acceptance flow: several models streaming side by side, one
  failing while the others complete, a refresh mid-run that loses and repeats nothing, saved
  results reopening from a link, and validation errors. The browser's output is checked
  against what the API stored.
- The app **refuses to start** without `APP_ENV`, or with `AUTH_MODE=dev` in production.
- **Auth (development):** protected routes need `Authorization: Bearer $DEV_AUTH_TOKEN`
  (default `dev-local-token`), which maps to the fixed subject `DEV_AUTH_SUBJECT`.
  Production refuses `AUTH_MODE=dev`, and `AUTH_MODE=supabase` refuses to start
  until Milestone 4, so there is no state in which requests go unverified.
- **Provider keys:** `GET /api/v1/providers`, and `GET`/`PUT`/`DELETE
  /api/v1/providers/{provider}/connection` with body `{"api_key": "..."}`. A key is checked
  with the provider before it is stored (an invalid replacement keeps the old key), encrypted
  at rest, never returned, and audited. Saving needs `CREDENTIAL_MASTER_KEYS` in `.env`
  (`cd backend && uv run python -m app.generate_credential_key`). Real providers appear only
  with `LIVE_PROVIDERS_ENABLED=true`; the mock rejects exactly the key `mock-invalid`.
- Every response carries `X-Request-ID`. Errors use one envelope:
  `{"error": {"code", "message", "details", "request_id"}}`.

## Continuous integration

[`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs on every push to `main` and on every pull request:

| Job | Checks |
|---|---|
| Backend | ruff, ruff format, mypy (strict), import-linter contracts, pytest against PostgreSQL 18 (`REQUIRE_DB=1`) |
| Frontend | oxlint, typecheck, Prettier, Vitest, production build |
| End-to-end | `docker compose up --wait` (from `.env.example`), then Playwright on Chromium; stack logs and the report are kept if it fails |
| Docker | backend image builds |
| Security | pip-audit, pnpm audit, gitleaks over the full git history |

CI never needs provider API keys. Actions are pinned to commit SHAs, and the token is read-only.

## Engineering conventions

- **Secrets:** never committed. `.env` is git-ignored; `.env.example` holds placeholders only.
- **Providers:** the mock provider is the default. Live calls are opt-in and cost-bearing.
- **Dependency direction:** API → application → domain. Infrastructure implements
  domain interfaces. Domain and application never import FastAPI or provider SDKs.
- **Small steps:** each change is tested and traceable to a PRD requirement.

## License

[MIT](LICENSE)
