"""Step 4.4: runs use their owner's stored key (FR-03, ADR-006, TDD §6, §9)."""

import logging
import os
import uuid
from collections.abc import AsyncGenerator
from datetime import UTC, datetime

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.application.execute_run import ClaimedRun
from app.domain.generation import (
    CancellationOutcome,
    CredentialValidation,
    GenerationRequest,
    GenerationResult,
    GenerationSettings,
    ProviderError,
    ProviderErrorCode,
    StreamCompleted,
    StreamEvent,
    TextDelta,
)
from app.domain.providers import ConnectionStatus, Provider
from app.domain.providers.connections import ValidatedCredential
from app.domain.providers.credentials import CredentialContext
from app.infrastructure.crypto import EnvelopeCipher, LocalKeyProvider
from app.infrastructure.persistence.repositories.provider_connections import (
    SqlProviderConnectionRepository,
)
from app.infrastructure.persistence.tables import ModelRunRow
from app.infrastructure.provider_adapters.mock import MockAdapter
from app.infrastructure.provider_adapters.registry import AdapterRegistry
from app.infrastructure.workers.credentials import MOCK_CREDENTIAL, StoredCredentialSource
from tests.integration.test_start_experiment_api import ALICE, BOB, client_for, key, make_app
from tests.integration.test_worker_execution import drain, worker

pytestmark = pytest.mark.integration

Sessions = async_sessionmaker[AsyncSession]
CIPHER = EnvelopeCipher(LocalKeyProvider({1: os.urandom(32)}, 1))
ALICE_KEY = "sk-alice-openai-key-0001"
BOB_KEY = "sk-bob-openai-key-0002"
URL = "/api/v1/experiments"


class RecordingOpenAI:
    """Stands in for the M5 OpenAI adapter and records the credential it was given."""

    def __init__(self) -> None:
        self.credentials: list[str] = []

    async def stream(
        self, request: GenerationRequest, credential: SecretStr
    ) -> AsyncGenerator[StreamEvent]:
        self.credentials.append(credential.get_secret_value())
        yield TextDelta("hello")
        yield StreamCompleted(usage=None, finish_reason="stop")

    async def generate(self, request: GenerationRequest, credential: SecretStr) -> GenerationResult:
        raise NotImplementedError

    async def validate_credential(self, credential: SecretStr) -> CredentialValidation:
        return CredentialValidation(valid=True)

    async def cancel(self, provider_request_id: str) -> CancellationOutcome:
        return CancellationOutcome.UNSUPPORTED


@pytest.fixture
async def openai_model(sessions: Sessions, models: dict[str, uuid.UUID]) -> uuid.UUID:
    """An OpenAI catalogue entry with the same capabilities as mock-fast."""
    async with sessions() as session, session.begin():
        model_id = await session.scalar(
            text(
                "INSERT INTO models (provider, provider_model_id, display_name, status, "
                "max_output_tokens, capabilities) SELECT 'openai', 'gpt-test', 'GPT Test', "
                "'active', max_output_tokens, capabilities FROM models "
                "WHERE provider_model_id = 'mock-fast' RETURNING id"
            )
        )
    assert isinstance(model_id, uuid.UUID)
    return model_id


async def user_id(sessions: Sessions, subject: str) -> uuid.UUID:
    async with sessions() as session:
        value = await session.scalar(
            text("SELECT id FROM users WHERE auth_subject = :s"), {"s": subject}
        )
    assert isinstance(value, uuid.UUID)
    return value


async def connect(
    sessions: Sessions, owner: uuid.UUID, api_key: str, status: ConnectionStatus | None = None
) -> None:
    encrypted = await CIPHER.encrypt(SecretStr(api_key), CredentialContext(owner, Provider.OPENAI))
    async with sessions() as session, session.begin():
        repo = SqlProviderConnectionRepository(session, owner)
        await repo.save(Provider.OPENAI, ValidatedCredential(encrypted, None, datetime.now(UTC)))
        if status is not None:
            await repo.set_status(Provider.OPENAI, status)


def openai_app(database_url: str, token: str) -> FastAPI:
    app = make_app(database_url, token=token)
    # This deployment can run OpenAI models (real adapters arrive in M5).
    app.state.adapters = AdapterRegistry(
        {Provider.MOCK: MockAdapter(), Provider.OPENAI: RecordingOpenAI()}
    )
    return app


async def post_run(app: FastAPI, token: str, *model_ids: uuid.UUID) -> httpx.Response:
    async with app.router.lifespan_context(app), await client_for(app, token) as client:
        return await client.post(
            URL,
            json={"prompt": "Hello", "models": [{"model_id": str(m)} for m in model_ids]},
            headers=key(),
        )


def claimed(owner: uuid.UUID, provider: Provider = Provider.OPENAI) -> ClaimedRun:
    return ClaimedRun(
        id=uuid.uuid4(),
        execution_id=uuid.uuid4(),
        user_id=owner,
        provider=provider,
        provider_model_id="gpt-test",
        prompt="Hello",
        system_prompt=None,
        settings=GenerationSettings(),
        attempt=1,
    )


# --- starting a run checks the connection --------------------------------------------------


async def test_running_without_a_connected_key_is_refused_up_front(
    schema_at_head: str, sessions: Sessions, openai_model: uuid.UUID, models: dict[str, uuid.UUID]
) -> None:
    response = await post_run(openai_app(schema_at_head, ALICE), ALICE, openai_model)
    assert response.status_code == 422
    issues = response.json()["error"]["details"]
    assert [(i["code"], i["model_id"]) for i in issues] == [
        ("provider_not_connected", str(openai_model))
    ]
    assert "Connect your OpenAI API key" in issues[0]["message"]
    # The mock provider never needs a key.
    mock_only = await post_run(openai_app(schema_at_head, ALICE), ALICE, models["mock-fast"])
    assert mock_only.status_code == 201


async def test_a_draft_can_be_saved_before_connecting(
    schema_at_head: str, sessions: Sessions, openai_model: uuid.UUID
) -> None:
    app = openai_app(schema_at_head, ALICE)
    async with app.router.lifespan_context(app), await client_for(app, ALICE) as client:
        response = await client.post(
            URL,
            json={"prompt": "Hello", "models": [{"model_id": str(openai_model)}], "run": False},
        )
    assert response.status_code == 201, response.text
    assert response.json()["execution"] is None


async def test_a_key_marked_invalid_is_refused_with_its_own_reason(
    schema_at_head: str, sessions: Sessions, openai_model: uuid.UUID
) -> None:
    app = openai_app(schema_at_head, ALICE)
    await post_run(app, ALICE, openai_model)  # creates Alice's user row
    await connect(sessions, await user_id(sessions, ALICE), ALICE_KEY, ConnectionStatus.INVALID)
    response = await post_run(openai_app(schema_at_head, ALICE), ALICE, openai_model)
    assert response.status_code == 422
    assert response.json()["error"]["details"][0]["code"] == "provider_key_invalid"


async def test_another_users_key_does_not_count(
    schema_at_head: str, sessions: Sessions, openai_model: uuid.UUID
) -> None:
    await post_run(openai_app(schema_at_head, BOB), BOB, openai_model)
    await connect(sessions, await user_id(sessions, BOB), BOB_KEY)
    response = await post_run(openai_app(schema_at_head, ALICE), ALICE, openai_model)
    assert response.status_code == 422
    assert response.json()["error"]["details"][0]["code"] == "provider_not_connected"


# --- the worker uses the owner's key --------------------------------------------------------


async def test_each_run_gets_its_own_owners_key(
    schema_at_head: str, sessions: Sessions, openai_model: uuid.UUID
) -> None:
    for token, api_key in ((ALICE, ALICE_KEY), (BOB, BOB_KEY)):
        await post_run(openai_app(schema_at_head, token), token, openai_model)  # 422: user row
        await connect(sessions, await user_id(sessions, token), api_key)
        response = await post_run(openai_app(schema_at_head, token), token, openai_model)
        assert response.status_code == 201, response.text

    adapter = RecordingOpenAI()
    source, _ = worker(
        sessions,
        registry=AdapterRegistry({Provider.OPENAI: adapter}),
        credentials=StoredCredentialSource(sessions, CIPHER),
    )
    await drain(source)
    assert sorted(adapter.credentials) == sorted([ALICE_KEY, BOB_KEY])
    async with sessions() as session:
        statuses = list(await session.scalars(select(ModelRunRow.status)))
    assert statuses == ["completed", "completed"]


async def test_a_key_removed_after_queueing_fails_the_run_before_submission(
    schema_at_head: str, sessions: Sessions, openai_model: uuid.UUID
) -> None:
    await post_run(openai_app(schema_at_head, ALICE), ALICE, openai_model)
    alice = await user_id(sessions, ALICE)
    await connect(sessions, alice, ALICE_KEY)
    assert (
        await post_run(openai_app(schema_at_head, ALICE), ALICE, openai_model)
    ).status_code == 201
    async with sessions() as session, session.begin():
        await SqlProviderConnectionRepository(session, alice).delete(Provider.OPENAI)

    adapter = RecordingOpenAI()
    source, _ = worker(
        sessions,
        registry=AdapterRegistry({Provider.OPENAI: adapter}),
        credentials=StoredCredentialSource(sessions, CIPHER),
    )
    await drain(source)
    assert adapter.credentials == []  # the provider was never called
    async with sessions() as session:
        run = await session.scalar(select(ModelRunRow))
    assert run is not None and run.status == "failed"
    assert run.submitted_at is None  # never treated as possibly billed (ADR-014)
    assert run.error is not None and run.error["code"] == "invalid_credentials"
    assert "No API key is connected" in run.error["message"]


# --- the credential source on its own -------------------------------------------------------


async def owners(sessions: Sessions) -> tuple[uuid.UUID, uuid.UUID]:
    async with sessions() as session, session.begin():
        ids = [
            await session.scalar(
                text("INSERT INTO users (auth_subject) VALUES (:s) RETURNING id"), {"s": s}
            )
            for s in ("alice", "bob")
        ]
    assert all(isinstance(i, uuid.UUID) for i in ids)
    return ids[0], ids[1]


@pytest.mark.parametrize(
    ("setup", "code", "text_part"),
    [
        ("none", ProviderErrorCode.INVALID_CREDENTIALS, "No API key is connected"),
        ("invalid", ProviderErrorCode.INVALID_CREDENTIALS, "rejected your saved API key"),
        ("no cipher", ProviderErrorCode.PROVIDER_UNAVAILABLE, "aren't configured"),
    ],
)
async def test_missing_unusable_or_unconfigured_keys_fail_clearly(
    sessions: Sessions, setup: str, code: ProviderErrorCode, text_part: str
) -> None:
    alice, _ = await owners(sessions)
    if setup == "invalid":
        await connect(sessions, alice, ALICE_KEY, ConnectionStatus.INVALID)
    source = StoredCredentialSource(sessions, None if setup == "no cipher" else CIPHER)
    with pytest.raises(ProviderError) as caught:
        await source.for_run(claimed(alice))
    assert caught.value.code is code and text_part in caught.value.message


async def test_a_key_that_cannot_be_decrypted_is_logged_for_operators_without_the_key(
    sessions: Sessions, caplog: pytest.LogCaptureFixture
) -> None:
    alice, _ = await owners(sessions)
    await connect(sessions, alice, ALICE_KEY)
    rotated_away = EnvelopeCipher(LocalKeyProvider({1: os.urandom(32)}, 1))  # wrong master key
    caplog.set_level(logging.INFO)
    with pytest.raises(ProviderError) as caught:
        await StoredCredentialSource(sessions, rotated_away).for_run(claimed(alice))
    assert "couldn't be read" in caught.value.message
    assert any(r.getMessage() == "credential_decryption_failed" for r in caplog.records)
    assert ALICE_KEY not in caplog.text


async def test_mock_runs_need_no_stored_key(sessions: Sessions) -> None:
    alice, _ = await owners(sessions)
    source = StoredCredentialSource(sessions, None)
    assert await source.for_run(claimed(alice, Provider.MOCK)) is MOCK_CREDENTIAL


async def test_the_owner_comes_from_the_run_not_anywhere_else(sessions: Sessions) -> None:
    alice, bob = await owners(sessions)
    await connect(sessions, alice, ALICE_KEY)
    await connect(sessions, bob, BOB_KEY)
    source = StoredCredentialSource(sessions, CIPHER)
    alice_key = await source.for_run(claimed(alice))
    bob_key = await source.for_run(claimed(bob))
    assert alice_key.get_secret_value() == ALICE_KEY
    assert bob_key.get_secret_value() == BOB_KEY
