# Security review: Milestone 4 (2026-12-26)

The threat review that TDD §9 asks for before release. Each threat lists what protects against
it and the test that would fail if the protection broke. "Open" items are not done yet.

## Threats

| Threat | Protection | Proven by |
|---|---|---|
| **Reading or changing another user's data (IDOR)** | Every query filters by the signed-in owner. Another user's ID gives the same 404 as a missing one. User IDs in requests are refused or ignored. | `test_access_control.py`: covers every route, and fails if a new route isn't classified |
| **Provider key exposure** | AES-256-GCM envelope encryption bound to its owner; decrypted only by the worker, just before use; never returned (last 4 characters only); redacted in logs; `no-store` responses | `test_credential_encryption.py`, `test_provider_connections*.py`, `test_run_credentials.py`, `test_log_redaction.py`, `provider-keys.spec.ts` |
| **Forged or stale sign-in** | Signature (project JWKS), issuer, audience, expiry and required claims all checked; dev sign-in refused in production | `test_supabase_auth.py`, `test_config.py` |
| **XSS** | React escapes all output; prompts and model output are never rendered as HTML; Content Security Policy and Trusted Types block injected script | `security.spec.ts` (runs real attacks in a browser), `csp.test.ts` |
| **Session theft** | The policy blocks sending data to other sites; short-lived tokens; PKCE; one-time codes removed from the URL; `Referrer-Policy: no-referrer` | `security.spec.ts`, `auth.test.tsx`; risk accepted in ADR-016 |
| **CSRF** | Doesn't apply: sign-in travels in an `Authorization` header, never a cookie. CORS allows only configured origins (no wildcard in production). | `test_access_control.py`, `test_config.py` |
| **Clickjacking** | `frame-ancestors 'none'`, `X-Frame-Options: DENY` | `security.spec.ts`, `test_http_security.py` |
| **SQL injection** | SQLAlchemy bound parameters everywhere; raw SQL takes only bound values | Code review; no user text is ever formatted into SQL |
| **Log injection and leaks** | Only safe request IDs accepted; no headers or bodies logged; validation errors don't echo input | `test_health_and_request_id.py`, `test_log_redaction.py`, `test_errors.py` |
| **Overload (denial of service)** | See limits below | `test_http_security.py`, `test_start_experiment_api.py`, `test_worker_execution.py` |
| **Vulnerable dependencies, committed secrets** | Dependency audit and secret scan on every push; actions pinned by SHA; the container runs as a non-root user | CI "Security" job |

## Limits

| What | Default | Setting |
|---|---|---|
| Request body | 1 MiB | `MAX_REQUEST_BODY_BYTES` |
| Prompt, system prompt (each) | 50,000 characters | `MAX_PROMPT_CHARS` |
| Models per experiment | 5 | `MAX_MODELS_PER_EXECUTION` |
| Experiments started, per user | 30 a minute | `EXPERIMENT_STARTS_PER_MINUTE` |
| Queued or running executions, per user | 5 | `MAX_ACTIVE_EXECUTIONS_PER_USER` |
| Provider key saves, per user | 10 a minute | `PROVIDER_KEY_SAVES_PER_MINUTE` |
| One model run | 120 s | `RUN_TIMEOUT_SECONDS` |
| Runs at once, per worker | 4 | `WORKER_CONCURRENCY` |

Supabase itself limits sign-in and sign-up attempts.

## Open

| Item | When |
|---|---|
| Per-provider concurrency limits | M5, with the real providers |
| Mark a connection `invalid` when a provider rejects it mid-run | M5 |
| Limit on open live streams per user (each is bounded to 30 minutes, but not their number) | Before production |
| Rate limits count per API process; several replicas need a shared store | Before production |
| Managed KMS for master keys (production refuses to start without one) | Before production, with hosting (ADR-008) |
| The web host must send the headers in `frontend/src/security/csp.ts` (`pageHeaders`); the policy itself is already in the page, but the clickjacking rule only works as a header | Before production, with hosting |
| PostgreSQL row-level security as a second layer | To revisit before production |
| Supabase production settings: redirect allowlist, email confirmation, MFA options, account deletion | Before production |
