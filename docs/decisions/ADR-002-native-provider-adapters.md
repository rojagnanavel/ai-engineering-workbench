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

## Implementation notes (step 3.1, 2026-12-20)
- The port is `app/domain/generation`: `ProviderAdapter` (Protocol), `GenerationRequest`,
  `GenerationSettings`, `UsageMetadata`, `GenerationResult`, `CredentialValidation`,
  `CancellationOutcome` and `ProviderError`. Adapters live in
  `app/infrastructure/provider_adapters/`, looked up through `AdapterRegistry` by `Provider`.
- Changes from the TDD §2 sketch (which it marks illustrative):
  - Stream events are a tagged union, `TextDelta | StreamCompleted`, instead of one class
    with optional fields. A stream is deltas followed by exactly one completion.
  - `stream()` returns an `AsyncGenerator`, because early close (`aclose()`) is part of the
    contract. It is how a cancelled run stops the underlying request.
  - The credential is a pydantic `SecretStr` (the TDD's `Secret`).
- `ProviderError` carries code, category, a safe message, retryable, retry_after_seconds,
  provider, model, provider_request_id and allowlisted diagnostics. Default retryability
  follows TDD §2. Whether to actually retry stays with the execution engine, because it also
  depends on `submitted_at` (ADR-014).
- The shared contract suite is `tests/contract/adapter_contract.py`. The mock passes it, and
  M5 adapters must pass it too.
- Finding: returning from inside `async for` leaves an async generator suspended, so its
  cleanup doesn't run. `generate()` and the future execution engine consume streams with
  `contextlib.aclosing`. A test asserts no stream stays open after success, failure or early close.
