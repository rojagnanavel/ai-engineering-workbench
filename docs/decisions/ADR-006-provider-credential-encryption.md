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
