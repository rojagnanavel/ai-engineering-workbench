"""Provider connections as the application sees them (FR-02, FR-03, TDD §9).

`ProviderConnection` is safe to return to a client: it has no key material.
Encrypted key material is only reachable through `get_encrypted`, which only
the credential service calls.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from pydantic import SecretStr

from app.domain.generation import CredentialValidation
from app.domain.providers import ConnectionStatus, CredentialAuditAction, Provider
from app.domain.providers.credentials import EncryptedCredential


@dataclass(frozen=True, slots=True)
class ProviderConnection:
    id: uuid.UUID
    provider: Provider
    status: ConnectionStatus
    key_hint: str | None
    validated_at: datetime
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class ValidatedCredential:
    """A key that has passed validation, encrypted and ready to store."""

    encrypted: EncryptedCredential
    key_hint: str | None  # None for keys too short to hint at safely
    validated_at: datetime


@dataclass(frozen=True, slots=True)
class CredentialAuditEvent:
    provider: Provider
    action: CredentialAuditAction
    key_hint: str | None
    error_code: str | None
    request_id: str | None
    occurred_at: datetime


class ProviderConnectionRepository(Protocol):
    """One owner's connections. Never commits: the caller owns the transaction."""

    async def lock(self, provider: Provider) -> None:
        """Serialise changes to this owner's connection for `provider` until commit.

        Taken before reading the current connection and changing it, so two
        concurrent saves can't both decide they are the first ("connected").
        """
        ...

    async def list(self) -> list[ProviderConnection]: ...

    async def get(self, provider: Provider) -> ProviderConnection | None: ...

    async def get_encrypted(self, provider: Provider) -> EncryptedCredential | None:
        """Key material, for the credential service only."""
        ...

    async def save(self, provider: Provider, credential: ValidatedCredential) -> ProviderConnection:
        """Store a validated key: insert, or replace the existing one in place.

        The status becomes ACTIVE: a key is stored only after it validates.
        """
        ...

    async def set_status(self, provider: Provider, status: ConnectionStatus) -> bool:
        """Returns False when there is no such connection."""
        ...

    async def delete(self, provider: Provider) -> ProviderConnection | None:
        """Delete the connection and its ciphertext. Returns what was deleted."""
        ...


class CredentialAuditLog(Protocol):
    """One owner's append-only credential audit trail."""

    async def record(
        self,
        provider: Provider,
        action: CredentialAuditAction,
        *,
        key_hint: str | None = None,
        error_code: str | None = None,
        request_id: str | None = None,
    ) -> None: ...

    async def history(self, limit: int = 50) -> list[CredentialAuditEvent]: ...


class CredentialValidator(Protocol):
    """Checks a key with its provider (FR-02). Every ProviderAdapter is one.

    Must make no billable call: listing models, not generating text (ADR-017).
    """

    async def validate_credential(self, credential: SecretStr) -> CredentialValidation: ...


def key_hint(credential: SecretStr) -> str | None:
    """A masked hint such as "…a1b2", so users can tell keys apart (FR-03).

    Only for keys long enough that four characters reveal little; shorter
    values (test keys) get no hint rather than most of the key.
    """
    value = credential.get_secret_value()
    return "…" + value[-4:] if len(value) >= 16 else None
