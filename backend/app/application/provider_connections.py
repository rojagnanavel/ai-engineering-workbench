"""Use cases for provider keys: connect or replace, and disconnect (FR-02, FR-03, TDD §9).

Order of a save, and why:
  1. Validate the key with the provider, *before* touching the database. That
     call can take seconds; holding a transaction or lock open across it would
     tie up a pooled connection and block the user's other requests.
  2. On failure: record it in the audit trail and stop. Any existing key is
     untouched, so a bad replacement never breaks a working connection.
  3. On success: encrypt, then lock (owner, provider), read the current state,
     save, audit, commit, all in one short transaction.
"""

import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime

from pydantic import SecretStr

from app.application.start_experiment import Transaction
from app.domain.generation import ProviderError, ProviderErrorCode
from app.domain.providers import CredentialAuditAction, Provider
from app.domain.providers.connections import (
    CredentialAuditLog,
    CredentialValidator,
    ProviderConnection,
    ProviderConnectionRepository,
    ValidatedCredential,
    key_hint,
)
from app.domain.providers.credentials import CredentialCipher, CredentialContext


class ProviderNotAvailableError(Exception):
    """This deployment can't check keys for the provider (e.g. live providers off)."""


class InvalidProviderKeyError(Exception):
    """The provider rejected the key. Nothing was stored."""

    def __init__(self, error: ProviderError) -> None:
        super().__init__(error.message)
        self.error = error


class KeyCheckFailedError(Exception):
    """The key couldn't be checked (rate limit, timeout, outage). Nothing was stored."""

    def __init__(self, error: ProviderError) -> None:
        super().__init__(error.message)
        self.error = error


@dataclass(frozen=True, slots=True)
class ConnectionDeps:
    """What the use cases need, all scoped to one owner."""

    owner_id: uuid.UUID
    connections: ProviderConnectionRepository
    audit: CredentialAuditLog
    transaction: Transaction
    request_id: str | None = None


@dataclass(frozen=True, slots=True)
class SavedConnection:
    connection: ProviderConnection
    replaced: bool  # False: the first key for this provider


async def save_provider_key(
    provider: Provider,
    api_key: SecretStr,
    deps: ConnectionDeps,
    *,
    validators: Mapping[Provider, CredentialValidator],
    cipher: CredentialCipher,
    clock: Callable[[], datetime],
) -> SavedConnection:
    validator = validators.get(provider)
    if validator is None:
        raise ProviderNotAvailableError(provider.value)
    hint = key_hint(api_key)

    result = await validator.validate_credential(api_key)
    if not result.valid:
        error = result.error or ProviderError(
            ProviderErrorCode.UNKNOWN, provider=provider.value, model="*"
        )
        await deps.audit.record(
            provider,
            CredentialAuditAction.VALIDATION_FAILED,
            key_hint=hint,
            error_code=error.code.value,
            request_id=deps.request_id,
        )
        await deps.transaction.commit()
        if error.code is ProviderErrorCode.INVALID_CREDENTIALS:
            raise InvalidProviderKeyError(error)
        raise KeyCheckFailedError(error)

    encrypted = await cipher.encrypt(api_key, CredentialContext(deps.owner_id, provider))
    await deps.connections.lock(provider)
    existing = await deps.connections.get(provider)
    connection = await deps.connections.save(
        provider, ValidatedCredential(encrypted=encrypted, key_hint=hint, validated_at=clock())
    )
    await deps.audit.record(
        provider,
        CredentialAuditAction.REPLACED if existing else CredentialAuditAction.CONNECTED,
        key_hint=hint,
        request_id=deps.request_id,
    )
    await deps.transaction.commit()
    return SavedConnection(connection=connection, replaced=existing is not None)


async def disconnect_provider(provider: Provider, deps: ConnectionDeps) -> bool:
    """Delete the connection and its encrypted key. False when there was none."""
    await deps.connections.lock(provider)
    deleted = await deps.connections.delete(provider)
    if deleted is None:
        await deps.transaction.rollback()
        return False
    await deps.audit.record(
        provider,
        CredentialAuditAction.DISCONNECTED,
        key_hint=deleted.key_hint,
        request_id=deps.request_id,
    )
    await deps.transaction.commit()
    return True
