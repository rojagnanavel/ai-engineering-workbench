"""Owner-scoped persistence for provider connections and their audit trail.

Every statement filters on `user_id = owner` (a SQL tripwire test checks this),
and the plain reads never select the encrypted columns, so key material can't
leak through a listing by accident.
"""

import uuid
from datetime import datetime

from sqlalchemy import ColumnElement, Row, delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.providers import ConnectionStatus, CredentialAuditAction, Provider
from app.domain.providers.connections import (
    CredentialAuditEvent,
    ProviderConnection,
    ValidatedCredential,
)
from app.domain.providers.credentials import EncryptedCredential
from app.infrastructure.persistence.tables import CredentialAuditEventRow, ProviderConnectionRow

_T = ProviderConnectionRow
# Safe-to-show columns only. The encrypted ones are read by get_encrypted alone.
_PUBLIC_COLUMNS = (
    _T.id,
    _T.provider,
    _T.status,
    _T.key_hint,
    _T.validated_at,
    _T.created_at,
    _T.updated_at,
)


# id, provider, status, key_hint, validated_at, created_at, updated_at
_PublicRow = Row[uuid.UUID, str, str, str | None, datetime, datetime, datetime]


def _connection(row: _PublicRow) -> ProviderConnection:
    return ProviderConnection(
        id=row.id,
        provider=Provider(row.provider),
        status=ConnectionStatus(row.status),
        key_hint=row.key_hint,
        validated_at=row.validated_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


class SqlProviderConnectionRepository:
    def __init__(self, session: AsyncSession, owner_id: uuid.UUID) -> None:
        self._session = session
        self._owner_id = owner_id

    def _mine(self, provider: Provider | None = None) -> list[ColumnElement[bool]]:
        conditions: list[ColumnElement[bool]] = [_T.user_id == self._owner_id]
        if provider is not None:
            conditions.append(_T.provider == provider.value)
        return conditions

    async def lock(self, provider: Provider) -> None:
        # Transaction-scoped: released at commit or rollback. Other users and
        # other providers never wait on it.
        await self._session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
            {"lock_key": f"provider-connection:{self._owner_id}:{provider.value}"},
        )

    async def list(self) -> list[ProviderConnection]:
        rows = await self._session.execute(
            select(*_PUBLIC_COLUMNS).where(*self._mine()).order_by(_T.provider)
        )
        return [_connection(row) for row in rows]

    async def get(self, provider: Provider) -> ProviderConnection | None:
        row = (
            await self._session.execute(select(*_PUBLIC_COLUMNS).where(*self._mine(provider)))
        ).one_or_none()
        return None if row is None else _connection(row)

    async def get_encrypted(self, provider: Provider) -> EncryptedCredential | None:
        row = (
            await self._session.execute(
                select(_T.ciphertext, _T.nonce, _T.wrapped_data_key, _T.key_version).where(
                    *self._mine(provider)
                )
            )
        ).one_or_none()
        if row is None:
            return None
        return EncryptedCredential(
            ciphertext=row.ciphertext,
            nonce=row.nonce,
            wrapped_data_key=row.wrapped_data_key,
            key_version=row.key_version,
        )

    async def save(self, provider: Provider, credential: ValidatedCredential) -> ProviderConnection:
        encrypted = credential.encrypted
        values = {
            "status": ConnectionStatus.ACTIVE.value,
            "key_hint": credential.key_hint,
            "ciphertext": encrypted.ciphertext,
            "nonce": encrypted.nonce,
            "wrapped_data_key": encrypted.wrapped_data_key,
            "key_version": encrypted.key_version,
            "validated_at": credential.validated_at,
        }
        # One statement, so the old key is replaced atomically: there is no
        # moment with no key, or with the new hint but the old ciphertext.
        statement = (
            insert(_T)
            .values(user_id=self._owner_id, provider=provider.value, **values)
            .on_conflict_do_update(
                constraint="uq_provider_connections_user_provider",
                # onupdate= doesn't apply to ON CONFLICT, so set updated_at here.
                # The conflict target is (user_id, provider), so the row being
                # replaced is always this owner's own.
                set_={**values, "updated_at": func.now()},
            )
            .returning(*_PUBLIC_COLUMNS)
        )
        return _connection((await self._session.execute(statement)).one())

    async def set_status(self, provider: Provider, status: ConnectionStatus) -> bool:
        result = await self._session.execute(
            update(_T)
            .where(*self._mine(provider))
            .values(status=status.value, updated_at=func.now())
            .returning(_T.id)
        )
        return result.one_or_none() is not None

    async def delete(self, provider: Provider) -> ProviderConnection | None:
        row = (
            await self._session.execute(
                delete(_T).where(*self._mine(provider)).returning(*_PUBLIC_COLUMNS)
            )
        ).one_or_none()
        return None if row is None else _connection(row)


class SqlCredentialAuditLog:
    def __init__(self, session: AsyncSession, owner_id: uuid.UUID) -> None:
        self._session = session
        self._owner_id = owner_id

    async def record(
        self,
        provider: Provider,
        action: CredentialAuditAction,
        *,
        key_hint: str | None = None,
        error_code: str | None = None,
        request_id: str | None = None,
    ) -> None:
        await self._session.execute(
            insert(CredentialAuditEventRow).values(
                user_id=self._owner_id,
                provider=provider.value,
                action=action.value,
                key_hint=key_hint,
                error_code=error_code,
                request_id=request_id,
            )
        )

    async def history(self, limit: int = 50) -> list[CredentialAuditEvent]:
        if not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200")
        a = CredentialAuditEventRow
        rows = await self._session.scalars(
            select(a)
            .where(a.user_id == self._owner_id)
            .order_by(a.occurred_at.desc(), a.id.desc())
            .limit(limit)
        )
        return [
            CredentialAuditEvent(
                provider=Provider(row.provider),
                action=CredentialAuditAction(row.action),
                key_hint=row.key_hint,
                error_code=row.error_code,
                request_id=row.request_id,
                occurred_at=row.occurred_at,
            )
            for row in rows
        ]
