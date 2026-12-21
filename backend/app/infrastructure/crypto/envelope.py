"""Envelope encryption for provider API keys (ADR-006, TDD §9).

Each API key gets its own random 256-bit data key:

    API key --AES-256-GCM(data key)--> ciphertext            (stored)
    data key --master key (KeyProvider)--> wrapped data key  (stored)

Why two layers: the master key never touches API keys directly, so it can
live in a KMS that only ever sees 32-byte data keys, and rotating it means
re-wrapping small data keys rather than re-encrypting every secret.

Both layers bind the CredentialContext (user + provider) as AES-GCM
associated data: authenticated, not secret. Moving ciphertext to another row
makes decryption fail.
"""

import os
from typing import Protocol

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import SecretStr

from app.domain.providers.credentials import (
    CredentialContext,
    CredentialDecryptionError,
    EncryptedCredential,
)

NONCE_BYTES = 12  # the AES-GCM standard size; random nonces are safe at this volume
DATA_KEY_BITS = 256


class KeyProvider(Protocol):
    """Holds the master keys. Local today; a managed KMS in production (ADR-006)."""

    @property
    def active_version(self) -> int: ...

    async def wrap(self, data_key: bytes, associated_data: bytes) -> tuple[int, bytes]:
        """Encrypt a data key under the active master key: (version, wrapped)."""
        ...

    async def unwrap(self, version: int, wrapped: bytes, associated_data: bytes) -> bytes:
        """Raises CredentialDecryptionError (unknown version or failed check)."""
        ...


class EnvelopeCipher:
    """CredentialCipher implementation (see app.domain.providers.credentials)."""

    def __init__(self, keys: KeyProvider) -> None:
        self._keys = keys

    async def encrypt(self, secret: SecretStr, context: CredentialContext) -> EncryptedCredential:
        aad = context.associated_data()
        data_key = AESGCM.generate_key(bit_length=DATA_KEY_BITS)
        nonce = os.urandom(NONCE_BYTES)
        ciphertext = AESGCM(data_key).encrypt(nonce, secret.get_secret_value().encode(), aad)
        version, wrapped = await self._keys.wrap(data_key, aad)
        return EncryptedCredential(
            ciphertext=ciphertext, nonce=nonce, wrapped_data_key=wrapped, key_version=version
        )

    async def decrypt(self, stored: EncryptedCredential, context: CredentialContext) -> SecretStr:
        aad = context.associated_data()
        data_key = await self._keys.unwrap(stored.key_version, stored.wrapped_data_key, aad)
        try:
            plaintext = AESGCM(data_key).decrypt(stored.nonce, stored.ciphertext, aad)
        except (InvalidTag, ValueError):  # ValueError: malformed nonce
            # `from None`: the cryptography traceback adds nothing and could
            # tempt someone to log internals. The message stays generic.
            raise CredentialDecryptionError("stored credential could not be decrypted") from None
        # Python can't reliably wipe memory; SecretStr at least keeps the
        # value out of repr(), logs and tracebacks from here on.
        return SecretStr(plaintext.decode())

    async def rewrap(
        self, stored: EncryptedCredential, context: CredentialContext
    ) -> EncryptedCredential:
        if stored.key_version == self._keys.active_version:
            return stored
        aad = context.associated_data()
        data_key = await self._keys.unwrap(stored.key_version, stored.wrapped_data_key, aad)
        version, wrapped = await self._keys.wrap(data_key, aad)
        return EncryptedCredential(
            ciphertext=stored.ciphertext,
            nonce=stored.nonce,
            wrapped_data_key=wrapped,
            key_version=version,
        )
