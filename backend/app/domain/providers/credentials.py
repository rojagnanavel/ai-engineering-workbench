"""Port for protecting provider API keys at rest (FR-03, ADR-006, TDD §9).

The application only sees this interface. How keys are encrypted (envelope
encryption, which master key, a local key or a managed KMS) lives in
infrastructure, behind it.
"""

import uuid
from dataclasses import dataclass, field
from typing import Protocol

from pydantic import SecretStr

from app.domain.providers import Provider

# Bump only with a migration that re-encrypts or rewraps every stored key.
_CONTEXT_PREFIX = "workbench/provider-credential/v1"


@dataclass(frozen=True, slots=True)
class CredentialContext:
    """Whose key this is. Bound into the encryption, so it can't be moved.

    A stored key copied onto another user's or provider's row fails to
    decrypt, instead of silently working for someone else.
    """

    user_id: uuid.UUID
    provider: Provider

    def associated_data(self) -> bytes:
        return f"{_CONTEXT_PREFIX}/{self.user_id}/{self.provider.value}".encode()


@dataclass(frozen=True, slots=True)
class EncryptedCredential:
    """What gets stored. None of it reveals the key without a master key.

    - ciphertext: the API key encrypted with a per-key data key; AES-GCM
      appends its 16-byte authentication tag, so tampering is detected.
    - nonce: unique per encryption (12 bytes).
    - wrapped_data_key: the data key, itself encrypted by master key
      `key_version`. Opaque: its format belongs to the key provider.
    - key_version: which master key wrapped the data key (for rotation).
    """

    ciphertext: bytes = field(repr=False)
    nonce: bytes = field(repr=False)
    wrapped_data_key: bytes = field(repr=False)
    key_version: int


class CredentialDecryptionError(Exception):
    """A stored key couldn't be decrypted.

    Deliberately carries no detail about why (tampered data, wrong owner,
    missing master key version): the cause is for operators, through logs
    with a request ID, not for the caller.
    """


class CredentialCipher(Protocol):
    """Encrypts and decrypts provider keys. Async, because a KMS is remote."""

    async def encrypt(
        self, secret: SecretStr, context: CredentialContext
    ) -> EncryptedCredential: ...

    async def decrypt(self, stored: EncryptedCredential, context: CredentialContext) -> SecretStr:
        """Raises CredentialDecryptionError; never returns a partial or wrong key."""
        ...

    async def rewrap(
        self, stored: EncryptedCredential, context: CredentialContext
    ) -> EncryptedCredential:
        """Re-wrap the data key under the active master key (key rotation).

        The API key itself is never decrypted by this: only its data key is.
        Returns `stored` unchanged when it already uses the active version.
        """
        ...
