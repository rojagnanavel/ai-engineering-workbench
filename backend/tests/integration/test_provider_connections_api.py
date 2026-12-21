"""Step 4.3: /api/v1/providers end to end (FR-02, FR-03, TDD §6, §9).

Uses the mock provider, which rejects exactly the key "mock-invalid".
"""

import base64
import json
import logging
import os
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging import JsonFormatter
from app.domain.generation import CredentialValidation, ProviderError, ProviderErrorCode
from app.domain.providers import Provider
from app.domain.providers.credentials import CredentialContext
from app.infrastructure.persistence.repositories.provider_connections import (
    SqlCredentialAuditLog,
    SqlProviderConnectionRepository,
)
from tests.integration.test_start_experiment_api import ALICE, BOB, client_for, make_app

pytestmark = pytest.mark.integration

Sessions = async_sessionmaker[AsyncSession]
URL = "/api/v1/providers"
MOCK = f"{URL}/mock/connection"
MASTER_KEYS = f"1:{base64.b64encode(os.urandom(32)).decode()}"
FIRST_KEY = "mock-first-key-0001-AAAA"
SECOND_KEY = "mock-second-key-0002-BBBB"


def app_for(database_url: str, token: str = ALICE, **overrides: Any) -> FastAPI:
    return make_app(database_url, token=token, credential_master_keys=MASTER_KEYS, **overrides)


async def started(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with app.router.lifespan_context(app), await client_for(app, ALICE) as client:
        yield client


@pytest.fixture
async def alice_app(schema_at_head: str) -> FastAPI:
    return app_for(schema_at_head)


@pytest.fixture
async def alice(alice_app: FastAPI, sessions: Sessions) -> AsyncIterator[httpx.AsyncClient]:
    # `sessions` (via db_engine) empties every table after the test.
    async for client in started(alice_app):
        yield client


async def put_key(client: httpx.AsyncClient, key: str, url: str = MOCK) -> httpx.Response:
    return await client.put(url, json={"api_key": key})


async def alice_id(sessions: Sessions) -> uuid.UUID:
    async with sessions() as session:
        value = await session.scalar(
            text("SELECT id FROM users WHERE auth_subject = :s"), {"s": ALICE}
        )
    assert isinstance(value, uuid.UUID)
    return value


async def audit_actions(sessions: Sessions) -> list[tuple[str, str | None]]:
    async with sessions() as session:
        events = await SqlCredentialAuditLog(session, await alice_id(sessions)).history()
    return [(e.action.value, e.error_code) for e in reversed(events)]


async def stored_key(app: FastAPI, sessions: Sessions) -> str:
    owner = await alice_id(sessions)
    async with sessions() as session:
        stored = await SqlProviderConnectionRepository(session, owner).get_encrypted(Provider.MOCK)
    assert stored is not None
    secret = await app.state.credential_cipher.decrypt(
        stored, CredentialContext(owner, Provider.MOCK)
    )
    return str(secret.get_secret_value())


# --- the main flows -------------------------------------------------------------------------


async def test_listing_shows_available_providers_and_no_connections_yet(
    alice: httpx.AsyncClient,
) -> None:
    response = await alice.get(URL)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    # Live providers are off in tests, so only the mock is connectable.
    assert response.json() == {
        "providers": [
            {
                "provider": "mock",
                "display_name": "Mock (development)",
                "key_required": False,
                "connection": None,
            }
        ]
    }


async def test_connect_then_replace(
    alice: httpx.AsyncClient, alice_app: FastAPI, sessions: Sessions
) -> None:
    first = await put_key(alice, FIRST_KEY)
    assert first.status_code == 201
    assert first.headers["cache-control"] == "no-store"
    body = first.json()
    assert body["replaced"] is False
    assert body["connection"]["status"] == "active"
    assert body["connection"]["key_hint"] == "…AAAA"
    assert set(body["connection"]) == {
        "status",
        "key_hint",
        "validated_at",
        "created_at",
        "updated_at",
    }

    second = await put_key(alice, SECOND_KEY)
    assert second.status_code == 200 and second.json()["replaced"] is True
    assert (await alice.get(MOCK)).json()["key_hint"] == "…BBBB"
    assert await stored_key(alice_app, sessions) == SECOND_KEY
    assert await audit_actions(sessions) == [("connected", None), ("replaced", None)]

    listed = (await alice.get(URL)).json()["providers"][0]["connection"]
    assert listed["key_hint"] == "…BBBB"


async def test_an_invalid_replacement_keeps_the_working_key(
    alice: httpx.AsyncClient, alice_app: FastAPI, sessions: Sessions
) -> None:
    """Milestone 4 acceptance: an invalid replacement does not overwrite a valid key."""
    await put_key(alice, FIRST_KEY)
    before = (await alice.get(MOCK)).json()

    rejected = await put_key(alice, "mock-invalid")
    assert rejected.status_code == 422
    error = rejected.json()["error"]
    assert error["code"] == "provider_key_invalid"
    assert "rejected the API key" in error["message"]

    assert (await alice.get(MOCK)).json() == before  # same key, same timestamps
    assert await stored_key(alice_app, sessions) == FIRST_KEY
    assert await audit_actions(sessions) == [
        ("connected", None),
        ("validation_failed", "invalid_credentials"),
    ]


async def test_an_invalid_first_key_stores_nothing(
    alice: httpx.AsyncClient, sessions: Sessions
) -> None:
    assert (await put_key(alice, "mock-invalid")).status_code == 422
    assert (await alice.get(MOCK)).status_code == 404
    async with sessions() as session:
        assert await session.scalar(text("SELECT count(*) FROM provider_connections")) == 0


class Unreachable:
    async def validate_credential(self, credential: SecretStr) -> CredentialValidation:
        error = ProviderError(
            ProviderErrorCode.RATE_LIMITED, provider="mock", model="*", retry_after_seconds=7
        )
        return CredentialValidation(valid=False, error=error)


async def test_a_key_that_cannot_be_checked_is_not_saved_and_the_old_one_stays(
    alice: httpx.AsyncClient, alice_app: FastAPI, sessions: Sessions
) -> None:
    await put_key(alice, FIRST_KEY)
    alice_app.state.credential_validators[Provider.MOCK] = Unreachable()
    response = await put_key(alice, SECOND_KEY)
    assert response.status_code == 503
    assert response.headers["retry-after"] == "7"
    error = response.json()["error"]
    assert error["code"] == "provider_key_check_failed"
    assert error["details"] == {"retryable": True, "reason": "rate_limited"}
    assert await stored_key(alice_app, sessions) == FIRST_KEY
    assert (await audit_actions(sessions))[-1] == ("validation_failed", "rate_limited")


async def test_disconnect_deletes_the_key(alice: httpx.AsyncClient, sessions: Sessions) -> None:
    await put_key(alice, FIRST_KEY)
    response = await alice.delete(MOCK)
    assert response.status_code == 204 and response.headers["cache-control"] == "no-store"
    assert (await alice.get(MOCK)).json()["error"]["code"] == "not_connected"
    assert (await alice.delete(MOCK)).status_code == 404
    async with sessions() as session:
        assert await session.scalar(text("SELECT count(*) FROM provider_connections")) == 0
    assert (await audit_actions(sessions))[-1] == ("disconnected", None)


# --- validation, availability, limits -------------------------------------------------------


@pytest.mark.parametrize("name", ["acme", "openai", "MOCK"])
async def test_unknown_or_unavailable_providers_are_404(
    alice: httpx.AsyncClient, name: str
) -> None:
    url = f"{URL}/{name}/connection"
    for response in (
        await alice.get(url),
        await put_key(alice, FIRST_KEY, url),
        await alice.delete(url),
    ):
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "provider_not_available"


@pytest.mark.parametrize(
    "payload",
    [
        {"api_key": "has a space-1234"},
        {"api_key": "q7Zx9"},
        {"api_key": "x" * 513},
        {"api_key": "tab\tinside-12345"},
        {"api_key": FIRST_KEY, "extra": True},
        {},
    ],
    ids=["space", "too short", "too long", "control char", "unknown field", "missing"],
)
async def test_malformed_requests_are_rejected_without_echoing_the_key(
    alice: httpx.AsyncClient, payload: dict[str, Any]
) -> None:
    response = await alice.put(MOCK, json=payload)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"
    if "api_key" in payload:
        assert payload["api_key"] not in response.text


async def test_surrounding_whitespace_is_trimmed(
    alice: httpx.AsyncClient, alice_app: FastAPI, sessions: Sessions
) -> None:
    assert (await put_key(alice, f"  {FIRST_KEY}\n")).status_code == 201
    assert await stored_key(alice_app, sessions) == FIRST_KEY


async def test_saving_is_rate_limited_per_user(schema_at_head: str, sessions: Sessions) -> None:
    app = app_for(schema_at_head, provider_key_saves_per_minute=2)
    async for client in started(app):
        assert (await put_key(client, FIRST_KEY)).status_code == 201
        assert (await put_key(client, "mock-invalid")).status_code == 422  # counts too
        limited = await put_key(client, SECOND_KEY)
        assert limited.status_code == 429
        assert limited.json()["error"]["code"] == "rate_limited"
        assert 1 <= int(limited.headers["retry-after"]) <= 60
        assert (await client.get(MOCK)).json()["key_hint"] == "…AAAA"


async def test_without_master_keys_saving_is_unavailable_but_the_api_runs(
    schema_at_head: str, sessions: Sessions
) -> None:
    app = make_app(schema_at_head)  # no CREDENTIAL_MASTER_KEYS
    async for client in started(app):
        assert (await client.get(URL)).status_code == 200
        response = await put_key(client, FIRST_KEY)
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "credential_storage_not_configured"


async def test_requires_sign_in(alice_app: FastAPI, sessions: Sessions) -> None:
    async with (
        alice_app.router.lifespan_context(alice_app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=alice_app), base_url="http://test"
        ) as anonymous,
    ):
        for response in (
            await anonymous.get(URL),
            await anonymous.get(MOCK),
            await anonymous.put(MOCK, json={"api_key": FIRST_KEY}),
            await anonymous.delete(MOCK),
        ):
            assert response.status_code == 401


# --- isolation, and where keys may never appear ---------------------------------------------


async def test_users_never_see_or_change_each_others_connections(
    alice: httpx.AsyncClient, schema_at_head: str, sessions: Sessions
) -> None:
    await put_key(alice, FIRST_KEY)
    bob_app = app_for(schema_at_head, token=BOB)
    async with bob_app.router.lifespan_context(bob_app), await client_for(bob_app, BOB) as bob:
        assert (await bob.get(URL)).json()["providers"][0]["connection"] is None
        assert (await bob.get(MOCK)).status_code == 404
        assert (await bob.delete(MOCK)).status_code == 404
        assert (await put_key(bob, SECOND_KEY)).status_code == 201  # Bob's own row
    assert (await alice.get(MOCK)).json()["key_hint"] == "…AAAA"


async def test_validation_happens_outside_any_database_transaction(
    alice: httpx.AsyncClient, alice_app: FastAPI
) -> None:
    """A slow provider must not hold a pooled connection in a transaction (or a lock)."""
    observed: list[int] = []

    class Watching:
        async def validate_credential(self, credential: SecretStr) -> CredentialValidation:
            async with alice_app.state.db_engine.connect() as connection:
                count = await connection.scalar(
                    text(
                        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                        "AND state LIKE 'idle in transaction%' AND pid <> pg_backend_pid()"
                    )
                )
            observed.append(int(count or 0))
            return CredentialValidation(valid=True)

    alice_app.state.credential_validators[Provider.MOCK] = Watching()
    assert (await put_key(alice, FIRST_KEY)).status_code == 201
    assert observed == [0]


async def test_a_canary_key_never_appears_in_responses_logs_or_plaintext_storage(
    alice: httpx.AsyncClient, sessions: Sessions, caplog: pytest.LogCaptureFixture
) -> None:
    """The FR-03 promise, checked end to end with a unique marker key."""
    canary = f"sk-canary-{uuid.uuid4().hex}"
    marker = canary[10:30]  # a distinctive middle part, never in the 4-char hint
    caplog.set_level(logging.DEBUG)

    responses = [
        await put_key(alice, canary),
        await alice.get(MOCK),
        await alice.get(URL),
        await put_key(alice, canary),  # replace with itself
        await alice.put(MOCK, json={"api_key": canary, "unexpected": 1}),  # 422
        await alice.delete(MOCK),
    ]
    assert [r.status_code for r in responses] == [201, 200, 200, 200, 422, 204]
    for response in responses:
        assert marker not in response.text
        assert marker not in json.dumps(dict(response.headers))

    formatter = JsonFormatter()
    for record in caplog.records:
        assert marker not in formatter.format(record)
        assert marker not in record.getMessage()

    async with sessions() as session:
        dump = await session.scalar(
            text(
                "SELECT string_agg(t::text, ' ') FROM ("
                " SELECT row_to_json(c)::text AS t FROM provider_connections c"
                " UNION ALL SELECT row_to_json(a)::text FROM credential_audit_events a) rows"
            )
        )
    assert marker not in (dump or "")
