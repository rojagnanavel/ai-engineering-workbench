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
