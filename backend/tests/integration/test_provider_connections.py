"""Step 4.2: encrypted provider keys at rest, and the credential audit trail.

Constraint tests write bad rows with raw SQL, proving the database itself
refuses them even if application code has a bug.
"""

import asyncio
import os
import uuid
from datetime import UTC, datetime

import pytest
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.domain.providers import ConnectionStatus, CredentialAuditAction, Provider
from app.domain.providers.connections import ValidatedCredential
from app.domain.providers.credentials import CredentialContext, CredentialDecryptionError
from app.infrastructure.crypto import EnvelopeCipher, LocalKeyProvider
from app.infrastructure.persistence.repositories.provider_connections import (
    SqlCredentialAuditLog,
    SqlProviderConnectionRepository,
)
from tests.integration.test_experiment_repository import captured_sql
from tests.integration.test_users_and_schema import expect_violation, insert_user

pytestmark = pytest.mark.integration

Sessions = async_sessionmaker[AsyncSession]
CIPHER = EnvelopeCipher(LocalKeyProvider({1: os.urandom(32)}, 1))
KEY = SecretStr("sk-test-alice-0123456789-canary")
OTHER_KEY = SecretStr("sk-test-alice-replacement-9876")


@pytest.fixture
async def owners(sessions: Sessions) -> tuple[uuid.UUID, uuid.UUID]:
    return await insert_user(sessions, "alice"), await insert_user(sessions, "bob")


async def validated(owner: uuid.UUID, key: SecretStr, provider: Provider) -> ValidatedCredential:
    encrypted = await CIPHER.encrypt(key, CredentialContext(owner, provider))
    return ValidatedCredential(
        encrypted=encrypted,
        key_hint="…" + key.get_secret_value()[-4:],
        validated_at=datetime.now(UTC),
    )


async def save(
    sessions: Sessions, owner: uuid.UUID, key: SecretStr = KEY, provider: Provider = Provider.OPENAI
) -> None:
    async with sessions() as session, session.begin():
        repo = SqlProviderConnectionRepository(session, owner)
        await repo.lock(provider)
        await repo.save(provider, await validated(owner, key, provider))


# --- schema: the shape of stored key material ----------------------------------

CONNECTION_SQL = (
    "INSERT INTO provider_connections (user_id, provider, status, validated_at, "
    "ciphertext, nonce, wrapped_data_key, key_version) "
    "VALUES (:user_id, 'openai', 'active', now(), :ciphertext, :nonce, :wrapped, :version)"
)
GOOD = {"ciphertext": b"c" * 40, "nonce": b"n" * 12, "wrapped": b"w" * 60, "version": 1}


@pytest.mark.parametrize(
    ("change", "constraint"),
    [
        ({"nonce": b"n" * 11}, "ck_provider_connections_nonce_length"),
        ({"ciphertext": b"c" * 16}, "ck_provider_connections_ciphertext_length"),
        ({"wrapped": b""}, "ck_provider_connections_wrapped_data_key_present"),
        ({"version": 0}, "ck_provider_connections_key_version_positive"),
    ],
    ids=["short nonce", "tag-only ciphertext", "empty wrapped key", "version 0"],
)
async def test_malformed_key_material_is_refused(
    sessions: Sessions,
    owners: tuple[uuid.UUID, uuid.UUID],
    change: dict[str, object],
    constraint: str,
) -> None:
    await expect_violation(
        sessions, CONNECTION_SQL, constraint, user_id=owners[0], **{**GOOD, **change}
    )


async def test_a_connection_cannot_exist_without_key_material(
    sessions: Sessions, owners: tuple[uuid.UUID, uuid.UUID]
) -> None:
    async with sessions() as session:
        with pytest.raises(IntegrityError, match="ciphertext"):
            await session.execute(
                text(
                    "INSERT INTO provider_connections (user_id, provider, status, validated_at) "
                    "VALUES (:user_id, 'openai', 'active', now())"
                ),
                {"user_id": owners[0]},
            )


# --- schema: the audit trail -------------------------------------------------------

AUDIT_SQL = (
    "INSERT INTO credential_audit_events (user_id, provider, action, key_hint, error_code) "
    "VALUES (:user_id, 'openai', :action, :hint, :error_code)"
)


@pytest.mark.parametrize(
    ("action", "error_code", "constraint"),
    [
        ("revealed", None, "ck_credential_audit_events_action_valid"),
        ("validation_failed", "sk-Live-Key-123", "ck_credential_audit_events_error_code_format"),
        ("validation_failed", None, "ck_credential_audit_events_error_code_only_on_failure"),
        ("connected", "invalid_key", "ck_credential_audit_events_error_code_only_on_failure"),
    ],
    ids=["unknown action", "key-shaped error code", "failure without code", "code on success"],
)
async def test_audit_rows_have_nowhere_to_put_a_secret(
    sessions: Sessions,
    owners: tuple[uuid.UUID, uuid.UUID],
    action: str,
    error_code: str | None,
    constraint: str,
) -> None:
    await expect_violation(
        sessions,
        AUDIT_SQL,
        constraint,
        user_id=owners[0],
        action=action,
        hint=None,
        error_code=error_code,
    )


async def test_audit_hint_is_too_short_to_hold_a_key(
    sessions: Sessions, owners: tuple[uuid.UUID, uuid.UUID]
) -> None:
    async with sessions() as session:
        with pytest.raises(DBAPIError, match="too long"):
            await session.execute(
                text(AUDIT_SQL),
                {
                    "user_id": owners[0],
                    "action": "connected",
                    "hint": KEY.get_secret_value(),
                    "error_code": None,
                },
            )


async def test_audit_table_columns_are_exactly_the_safe_ones(sessions: Sessions) -> None:
    # A new column added later (say, "details text") must be a deliberate decision.
    async with sessions() as session:
        rows = await session.execute(
            text(
                "SELECT column_name, data_type, character_maximum_length "
                "FROM information_schema.columns WHERE table_name = 'credential_audit_events'"
            )
        )
        columns = {name: (kind, length) for name, kind, length in rows}
    assert columns == {
        "id": ("uuid", None),
        "user_id": ("uuid", None),
        "provider": ("character varying", 32),
        "action": ("character varying", 32),
        "key_hint": ("character varying", 16),
        "error_code": ("character varying", 64),
        "request_id": ("character varying", 64),
        "occurred_at": ("timestamp with time zone", None),
    }


async def test_audit_events_cannot_be_rewritten(
    sessions: Sessions, owners: tuple[uuid.UUID, uuid.UUID]
) -> None:
    async with sessions() as session, session.begin():
        await SqlCredentialAuditLog(session, owners[0]).record(
            Provider.OPENAI, CredentialAuditAction.CONNECTED, key_hint="…1234"
        )
    async with sessions() as session:
        with pytest.raises(DBAPIError, match="append-only"):
            await session.execute(text("UPDATE credential_audit_events SET key_hint = '…9999'"))


async def test_deleting_a_user_removes_their_audit_trail(
    sessions: Sessions, owners: tuple[uuid.UUID, uuid.UUID]
) -> None:
    alice, bob = owners
    async with sessions() as session, session.begin():
        for owner in owners:
            await SqlCredentialAuditLog(session, owner).record(
                Provider.OPENAI, CredentialAuditAction.CONNECTED, key_hint="…1234"
            )
    async with sessions() as session, session.begin():
        await session.execute(text("DELETE FROM users WHERE id = :id"), {"id": alice})
    async with sessions() as session:
        owners_left = set(
            await session.scalars(text("SELECT user_id FROM credential_audit_events"))
        )
    assert owners_left == {bob}


# --- repository ---------------------------------------------------------------------


async def test_save_get_and_decrypt(
    sessions: Sessions, owners: tuple[uuid.UUID, uuid.UUID]
) -> None:
    alice, _ = owners
    await save(sessions, alice)
    async with sessions() as session:
        repo = SqlProviderConnectionRepository(session, alice)
        connection = await repo.get(Provider.OPENAI)
        stored = await repo.get_encrypted(Provider.OPENAI)
    assert connection is not None and stored is not None
    assert connection.status is ConnectionStatus.ACTIVE
    assert connection.key_hint == "…nary"
    context = CredentialContext(alice, Provider.OPENAI)
    assert (await CIPHER.decrypt(stored, context)).get_secret_value() == KEY.get_secret_value()


async def test_saving_again_replaces_the_key_in_place(
    sessions: Sessions, owners: tuple[uuid.UUID, uuid.UUID]
) -> None:
    alice, _ = owners
    await save(sessions, alice)
    async with sessions() as session:
        repo = SqlProviderConnectionRepository(session, alice)
        before = await repo.get(Provider.OPENAI)
        await repo.set_status(Provider.OPENAI, ConnectionStatus.INVALID)
        await session.commit()
    await save(sessions, alice, OTHER_KEY)
    async with sessions() as session:
        repo = SqlProviderConnectionRepository(session, alice)
        after = await repo.get(Provider.OPENAI)
        stored = await repo.get_encrypted(Provider.OPENAI)
        assert len(await repo.list()) == 1
    assert before is not None and after is not None and stored is not None
    assert after.id == before.id and after.created_at == before.created_at
    assert after.updated_at > before.updated_at
    assert after.status is ConnectionStatus.ACTIVE  # a newly validated key is active again
    assert after.key_hint == "…9876"
    decrypted = await CIPHER.decrypt(stored, CredentialContext(alice, Provider.OPENAI))
    assert decrypted.get_secret_value() == OTHER_KEY.get_secret_value()


async def test_delete_removes_the_ciphertext(
    sessions: Sessions, owners: tuple[uuid.UUID, uuid.UUID]
) -> None:
    alice, _ = owners
    await save(sessions, alice)
    async with sessions() as session, session.begin():
        deleted = await SqlProviderConnectionRepository(session, alice).delete(Provider.OPENAI)
    assert deleted is not None and deleted.key_hint == "…nary"
    async with sessions() as session:
        assert await session.scalar(text("SELECT count(*) FROM provider_connections")) == 0
        repo = SqlProviderConnectionRepository(session, alice)
        assert await repo.get_encrypted(Provider.OPENAI) is None
        assert await repo.delete(Provider.OPENAI) is None
        assert await repo.set_status(Provider.OPENAI, ConnectionStatus.INVALID) is False


async def test_owners_never_see_or_change_each_others_connections(
    sessions: Sessions, owners: tuple[uuid.UUID, uuid.UUID]
) -> None:
    alice, bob = owners
    await save(sessions, alice)
    async with sessions() as session, session.begin():
        repo = SqlProviderConnectionRepository(session, bob)
        assert await repo.list() == []
        assert await repo.get(Provider.OPENAI) is None
        assert await repo.get_encrypted(Provider.OPENAI) is None
        assert await repo.set_status(Provider.OPENAI, ConnectionStatus.INVALID) is False
        assert await repo.delete(Provider.OPENAI) is None
    # Bob saving his own OpenAI key creates his row; Alice's is untouched.
    await save(sessions, bob, SecretStr("sk-test-bob-key-0000"))
    async with sessions() as session:
        alices = await SqlProviderConnectionRepository(session, alice).list()
        stored = await SqlProviderConnectionRepository(session, alice).get_encrypted(
            Provider.OPENAI
        )
    assert [(c.status, c.key_hint) for c in alices] == [(ConnectionStatus.ACTIVE, "…nary")]
    assert stored is not None
    decrypted = await CIPHER.decrypt(stored, CredentialContext(alice, Provider.OPENAI))
    assert decrypted.get_secret_value() == KEY.get_secret_value()


async def test_a_key_copied_into_another_users_row_does_not_decrypt(
    sessions: Sessions, owners: tuple[uuid.UUID, uuid.UUID]
) -> None:
    # What a SQL-injection or admin mistake might do: copy the stored blobs across.
    alice, bob = owners
    await save(sessions, alice)
    await save(sessions, bob, SecretStr("sk-test-bob-key-0000"))
    async with sessions() as session, session.begin():
        await session.execute(
            text(
                "UPDATE provider_connections AS b SET ciphertext = a.ciphertext, nonce = a.nonce, "
                "wrapped_data_key = a.wrapped_data_key FROM provider_connections AS a "
                "WHERE a.user_id = :alice AND b.user_id = :bob"
            ),
            {"alice": alice, "bob": bob},
        )
    async with sessions() as session:
        stolen = await SqlProviderConnectionRepository(session, bob).get_encrypted(Provider.OPENAI)
    assert stolen is not None
    with pytest.raises(CredentialDecryptionError):
        await CIPHER.decrypt(stolen, CredentialContext(bob, Provider.OPENAI))


async def test_audit_history_is_owner_scoped_and_newest_first(
    sessions: Sessions, owners: tuple[uuid.UUID, uuid.UUID]
) -> None:
    alice, bob = owners
    async with sessions() as session, session.begin():
        log = SqlCredentialAuditLog(session, alice)
        await log.record(Provider.OPENAI, CredentialAuditAction.CONNECTED, key_hint="…1111")
        await log.record(
            Provider.OPENAI,
            CredentialAuditAction.VALIDATION_FAILED,
            key_hint="…2222",
            error_code="invalid_key",
            request_id="req-1",
        )
        await SqlCredentialAuditLog(session, bob).record(
            Provider.GOOGLE, CredentialAuditAction.CONNECTED
        )
    async with sessions() as session:
        history = await SqlCredentialAuditLog(session, alice).history()
    assert [(e.action, e.key_hint, e.error_code) for e in history] == [
        (CredentialAuditAction.VALIDATION_FAILED, "…2222", "invalid_key"),
        (CredentialAuditAction.CONNECTED, "…1111", None),
    ]
    assert history[0].request_id == "req-1"


async def test_lock_serialises_changes_to_one_connection_only(
    sessions: Sessions, owners: tuple[uuid.UUID, uuid.UUID]
) -> None:
    alice, bob = owners
    async with sessions() as holder:
        await SqlProviderConnectionRepository(holder, alice).lock(Provider.OPENAI)

        async def take(owner: uuid.UUID, provider: Provider) -> None:
            async with sessions() as session, session.begin():
                await SqlProviderConnectionRepository(session, owner).lock(provider)

        # Other users, and Alice's other providers, don't wait.
        await asyncio.wait_for(take(bob, Provider.OPENAI), timeout=2)
        await asyncio.wait_for(take(alice, Provider.ANTHROPIC), timeout=2)
        # The same user + provider waits until the holder's transaction ends.
        waiter = asyncio.create_task(take(alice, Provider.OPENAI))
        await asyncio.sleep(0.3)
        assert not waiter.done()
        await holder.commit()
        await asyncio.wait_for(waiter, timeout=2)


async def test_every_statement_is_owner_scoped_and_reads_omit_key_material(
    db_engine: AsyncEngine, sessions: Sessions, owners: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """Tripwire on the SQL actually sent to PostgreSQL."""
    alice, _ = owners
    await save(sessions, alice)
    with captured_sql(db_engine) as statements:
        async with sessions() as session:
            repo = SqlProviderConnectionRepository(session, alice)
            log = SqlCredentialAuditLog(session, alice)
            await repo.list()
            await repo.get(Provider.OPENAI)
            await repo.get_encrypted(Provider.OPENAI)
            await repo.save(Provider.OPENAI, await validated(alice, KEY, Provider.OPENAI))
            await repo.set_status(Provider.OPENAI, ConnectionStatus.INVALID)
            await log.record(Provider.OPENAI, CredentialAuditAction.DISCONNECTED)
            await log.history()
            await repo.delete(Provider.OPENAI)
            await session.rollback()
    tables = ("provider_connections", "credential_audit_events")
    touching = [
        sql
        for sql in statements
        if any(f"{verb} {table}" in sql for verb in ("FROM", "UPDATE", "INTO") for table in tables)
    ]
    assert len(touching) == 8
    for sql in touching:
        if sql.startswith("INSERT"):
            assert "user_id" in sql.split("VALUES")[0], f"insert without owner: {sql}"
        else:
            assert ".user_id = " in sql, f"unscoped query: {sql}"
    # Only get_encrypted selects key material; save writes it but returns public columns.
    selects = [sql for sql in touching if sql.startswith("SELECT")]
    assert len([sql for sql in selects if "ciphertext" in sql.split(" FROM ")[0]]) == 1
    for sql in touching:
        if "RETURNING" in sql:
            assert "ciphertext" not in sql.split("RETURNING")[1], f"returns key material: {sql}"
