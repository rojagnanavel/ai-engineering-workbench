# ADR-017 — Check real provider keys in Milestone 4

- **Status:** Accepted (2026-12-21, Milestone 4 planning). Implemented in step 4.3.
- **Related requirements:** FR-02; TDD §2, §9; ADR-002

## Context
FR-02 requires a new or replacement key to be validated before it is stored, and it belongs
to Milestone 4. The OpenAI, Anthropic and Google generation adapters arrive in Milestone 5.

## Decision
Milestone 4 implements only `validate_credential` (already in the adapter contract) for the
three providers. Each check is one read-only, non-billable call, such as listing models, made
with the provider's native SDK (ADR-002). Generation (`stream`, `generate`) stays in M5.
The mock provider gets deterministic "valid" and "invalid" test keys, so CI never calls a
real provider.

## Consequences
- A key saved in M4 has really been checked.
- The validation calls are covered by the controlled, opt-in live tests (TDD §10); CI uses
  fakes at the SDK boundary.
- M5 extends these adapter classes instead of creating them.

## Implementation notes (step 4.3, 2026-12-21)
- `OpenAIAdapter`, `AnthropicAdapter` and `GoogleAdapter` (`app/infrastructure/provider_adapters/`)
  implement only `validate_credential` for now: `models.list()` (OpenAI), `models.list(limit=1)`
  (Anthropic) and `aio.models.list(page_size=1)` (Google), with SDK retries off and a hard
  timeout (`PROVIDER_KEY_CHECK_TIMEOUT_SECONDS`).
- Error mapping: 401/403 mean the key is invalid; Google reports a bad key as 400 with
  `API_KEY_INVALID`. 429 means rate-limited, 5xx and 529 mean unavailable, plus timeouts and
  connection errors. The provider's own error text is never passed on, because OpenAI's 401
  echoes part of the key.
- Real providers are registered only when `LIVE_PROVIDERS_ENABLED=true`, so a check is still
  an opt-in outbound call. Otherwise they return 404 `provider_not_available`.
- Tests point each real SDK at a local fake server (no network). Finding: `anthropic` 2.x
  sends API keys as `Authorization: Bearer`, not `x-api-key`.
- An invalid key gives 422 `provider_key_invalid`. A check that couldn't complete
  (rate-limited, timeout, outage) gives 503 `provider_key_check_failed`, with `retryable` and
  `Retry-After` when known. Neither stores anything; both are audited as `validation_failed`.
- The SDKs bring in `httpx2`, which Starlette's TestClient now prefers. That removed the long-
  standing httpx deprecation warning; TestClient response annotations now use `httpx2`.
