# ADR-006 — Provider credential encryption

- **Status:** Accepted design. KMS vendor deferred.
- **Related requirements:** FR-02, FR-03

## Decision
Envelope encryption with AES-256-GCM. In production, a managed KMS wraps the data
keys. Local development uses a separate local secret supplied through the environment.
Only the credential service decrypts.

## Consequences
- Supports key rotation and keeps a tight access boundary.
- KMS configuration and recovery become an operational dependency.

## Implementation notes (step 4.1, 2026-12-21)
- Port: `CredentialCipher` in `app/domain/providers/credentials.py` (async, because a KMS is
  remote). Implementation: `app/infrastructure/crypto/`, the only package allowed to import
  `cryptography` (an import-linter contract enforces this).
- Per key: a random 256-bit data key encrypts the API key with AES-256-GCM (12-byte random
  nonce; the 16-byte tag is appended to the ciphertext). A master key wraps the data key.
  Stored: `ciphertext`, `nonce`, `wrapped_data_key`, `key_version`.
- **Context binding:** `workbench/provider-credential/v1/{user_id}/{provider}` is AES-GCM
  associated data in *both* layers. A stored key moved to another user's or provider's row
  fails to decrypt. The wrap layer also binds the master-key version. Tests cover each layer
  on its own, including a key provider that ignores context, like a KMS without encryption context.
- **Rotation:** `CREDENTIAL_MASTER_KEYS="1:<b64>,2:<b64>"`. New keys use the active (default:
  highest) version; `rewrap()` moves a data key to the active version without decrypting the
  API key, after which old master keys can be removed.
- **Fail closed:** `CREDENTIAL_KEY_PROVIDER=local` is refused when `APP_ENV=production`, so
  production can't start until a managed KMS is chosen (deferred with hosting, ADR-008).
- Errors are generic (`CredentialDecryptionError`, with no cause chained), and settings
  errors never echo key material. Python can't reliably wipe memory, so decrypted keys are
  returned as `SecretStr` and kept for as short a time as possible.
- Dev keys: `uv run python -m app.generate_credential_key [version]`.

## Implementation notes (step 4.2, 2026-12-21)
- Migration `0004`: `provider_connections` gains `ciphertext`, `nonce`, `wrapped_data_key`
  (bytea) and `key_version`, all NOT NULL, with shape CHECKs (12-byte nonce, ciphertext longer
  than its 16-byte tag, non-empty wrapped key, version ≥ 1). Every connection holds a key, and
  disconnecting deletes the row, ciphertext included.
- `credential_audit_events` (TDD §9) records connected, replaced, validation_failed and
  disconnected events. It has no column that can hold a key: the hint is `varchar(16)`, and
  `error_code` must match `^[a-z_]{1,64}$` and appear only on failures. A trigger rejects
  UPDATE, so the trail is append-only. DELETE stays possible so that deleting an account
  cascades; retention is a release gate (TDD §9).
- `SqlProviderConnectionRepository` and `SqlCredentialAuditLog` are owner-scoped. Plain reads
  never select the encrypted columns; only `get_encrypted` does. `save` is one
  `INSERT ... ON CONFLICT DO UPDATE`, so a replacement is atomic. `lock(provider)` takes a
  transaction-scoped advisory lock on (owner, provider), so concurrent saves agree on
  "connected" versus "replaced". A SQL tripwire test checks owner scoping and which
  statements touch key material.

## Implementation notes (step 4.4, 2026-12-21)
- The worker's `StoredCredentialSource` replaces the M3 placeholder. It loads and decrypts the
  stored key of the **run's owner** (`ClaimedRun.user_id`, from the database row, never from a
  client), in a short session of its own, just before the provider call.
- Missing key, a key marked invalid, no master keys configured, or a key that won't decrypt:
  each raises `ProviderError` **before** `submitted_at` is set, so the run fails cleanly and is
  never treated as possibly billed (ADR-014). A decryption failure is an operator problem
  (a master key removed or changed). It is logged as `credential_decryption_failed`, without
  key material, and the user is asked to re-enter the key.
- Starting a run (not saving a draft) checks that each selected provider has an active
  connection (TDD §6 "account connection presence"). The 422 issues are `provider_not_connected`
  and `provider_key_invalid`. The mock provider never needs a key (`requires_connection`).
- Without master keys, API and worker still start, and mock runs still work. Saving a key
  returns 503, and real-provider runs fail with a clear error.
- Later (M5): when a provider rejects a stored key mid-run, mark the connection `invalid`.

## Implementation notes (step 4.7, 2026-12-22)
- The provider keys page (`frontend/src/features/provider-keys/`, `?page=keys`) holds a key only
  in the form field while it is typed. Saving is a plain request, not a TanStack `useMutation`,
  which would keep the key in its mutation cache for minutes.
- After a rejected or unverifiable replacement the page says the current key is unchanged, but
  only when a working key exists. The e2e suite proves the stored connection is identical.
- The e2e suite needs `CREDENTIAL_MASTER_KEYS`; CI generates one per run.
