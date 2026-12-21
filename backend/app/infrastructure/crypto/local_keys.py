"""Master keys from the environment: development and test only (ADR-006).

Production must use a managed KMS; settings refuse CREDENTIAL_KEY_PROVIDER=local
when APP_ENV=production. The wrapped data key is `nonce || AES-GCM(master
key, data key)`, with the key version bound into the associated data so a
wrapped key can't be relabelled as another version.
"""

import os
from collections.abc import Mapping

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.domain.providers.credentials import CredentialDecryptionError
from app.infrastructure.crypto.envelope import NONCE_BYTES


def _wrap_aad(version: int, associated_data: bytes) -> bytes:
    return b"wrap/v" + str(version).encode() + b"/" + associated_data


class LocalKeyProvider:
    def __init__(self, keys: Mapping[int, bytes], active_version: int) -> None:
        if active_version not in keys:
            raise ValueError(f"active master key version {active_version} is not configured")
        if any(len(key) != 32 for key in keys.values()):
            raise ValueError("every master key must be exactly 32 bytes (AES-256)")
        self._ciphers = {version: AESGCM(key) for version, key in keys.items()}
        self._active = active_version

    def __repr__(self) -> str:  # never show key material
        return f"LocalKeyProvider(versions={sorted(self._ciphers)}, active={self._active})"

    @property
    def active_version(self) -> int:
        return self._active

    async def wrap(self, data_key: bytes, associated_data: bytes) -> tuple[int, bytes]:
        nonce = os.urandom(NONCE_BYTES)
        wrapped = self._ciphers[self._active].encrypt(
            nonce, data_key, _wrap_aad(self._active, associated_data)
        )
        return self._active, nonce + wrapped

    async def unwrap(self, version: int, wrapped: bytes, associated_data: bytes) -> bytes:
        cipher = self._ciphers.get(version)
        if cipher is None:
            # A retired master key was removed while data still used it.
            raise CredentialDecryptionError("stored credential could not be decrypted")
        nonce, body = wrapped[:NONCE_BYTES], wrapped[NONCE_BYTES:]
        try:
            return cipher.decrypt(nonce, body, _wrap_aad(version, associated_data))
        except (InvalidTag, ValueError):
            raise CredentialDecryptionError("stored credential could not be decrypted") from None
