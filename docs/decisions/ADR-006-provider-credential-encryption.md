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
