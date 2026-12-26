"""Step 3.3: POST /api/v1/experiments, against PostgreSQL (ADR-010)."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.infrastructure.persistence.tables import (
    ExecutionEventRow,
    ExecutionRow,
    ExperimentModelConfigRow,
    ExperimentRow,
    ModelRunRow,
)
from app.main import create_app
from tests.conftest import make_settings

pytestmark = pytest.mark.integration

Sessions = async_sessionmaker[AsyncSession]
ALICE, BOB = "alice-token", "bob-token"
URL = "/api/v1/experiments"


async def client_for(app: FastAPI, token: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers={"Authorization": f"Bearer {token}"},
    )


def make_app(database_url: str, token: str = ALICE, **overrides: Any) -> FastAPI:
    values: dict[str, Any] = {
        "database_url": database_url,
        "mock_provider_enabled": True,
        "dev_auth_token": token,
        "dev_auth_subject": token,
        **overrides,
    }
    settings: Settings = make_settings(**values)
    return create_app(settings)


@pytest.fixture
async def alice(
    schema_at_head: str, models: dict[str, uuid.UUID]
) -> AsyncIterator[httpx.AsyncClient]:
    app = make_app(schema_at_head)
    async with app.router.lifespan_context(app), await client_for(app, ALICE) as client:
        yield client


def body(models: dict[str, uuid.UUID], *names: str, **extra: Any) -> dict[str, Any]:
    return {
        "prompt": "Explain database transactions to a new engineer.",
        "models": [
            {"model_id": str(models[name])} for name in (names or ("mock-fast", "mock-slow"))
        ],
        **extra,
    }


def key() -> dict[str, str]:
    return {"Idempotency-Key": str(uuid.uuid4())}


async def count(sessions: Sessions, table: Any) -> int:
    async with sessions() as session:
        return (await session.scalar(select(func.count()).select_from(table))) or 0


# --- happy path -------------------------------------------------------------------


async def test_creates_everything_in_one_go(
    alice: httpx.AsyncClient, models: dict[str, uuid.UUID], sessions: Sessions
) -> None:
    response = await alice.post(
        URL,
        json={
            **body(models),
            "models": [
                {"model_id": str(models["mock-slow"]), "settings": {"temperature": 0.2}},
                {"model_id": str(models["mock-fast"])},
            ],
        },
        headers=key(),
    )
    assert response.status_code == 201, response.text
    data = response.json()
    assert data["experiment"]["name"] == "Explain database transactions to a new engineer."
    execution = data["execution"]
    assert execution["status"] == "queued"
    assert [(r["position"], r["status"]) for r in execution["runs"]] == [
        (0, "queued"),
        (1, "queued"),
    ]
    assert [r["model_id"] for r in execution["runs"]] == [
        str(models["mock-slow"]),
        str(models["mock-fast"]),
    ]
    assert data["warnings"] == []

    async with sessions() as session:
        runs = list(await session.scalars(select(ModelRunRow).order_by(ModelRunRow.position)))
        events = list(
            await session.scalars(select(ExecutionEventRow).order_by(ExecutionEventRow.sequence))
        )
        stored = await session.scalar(select(ExecutionRow))
        configs = list(
            await session.scalars(
                select(ExperimentModelConfigRow).order_by(ExperimentModelConfigRow.position)
            )
        )
    # Effective settings: explicit values kept, catalogue defaults filled in (models.yaml).
    assert runs[0].settings_snapshot == {"temperature": 0.2, "max_output_tokens": 512}
    assert runs[1].settings_snapshot == {"temperature": 1.0, "top_p": 1.0, "max_output_tokens": 512}
    assert [c.settings for c in configs] == [
        r.settings_snapshot for r in runs
    ]  # ADR-011 write-back
    assert runs[0].model_snapshot["display_name"] == "Mock Slow"
    assert runs[0].provider_model_id == "mock-slow"
    assert stored is not None and stored.event_seq == 3
    assert stored.prompt_snapshot == "Explain database transactions to a new engineer."
    assert len(stored.config_snapshot["models"]) == 2
    assert [(e.sequence, e.event_type) for e in events] == [
        (1, "execution.accepted"),
        (2, "model_run.queued"),
        (3, "model_run.queued"),
    ]


async def test_deprecated_model_runs_with_a_warning(
    alice: httpx.AsyncClient, models: dict[str, uuid.UUID]
) -> None:
    response = await alice.post(URL, json=body(models, "mock-legacy"), headers=key())
    assert response.status_code == 201
    assert [w["code"] for w in response.json()["warnings"]] == ["model_deprecated"]


async def test_run_false_saves_a_draft_without_executing(
    alice: httpx.AsyncClient, models: dict[str, uuid.UUID], sessions: Sessions
) -> None:
    response = await alice.post(URL, json=body(models, run=False, name="Draft"))
    assert response.status_code == 201
    assert response.json()["execution"] is None
    assert await count(sessions, ExperimentRow) == 1
    assert await count(sessions, ExecutionRow) == 0


# --- idempotency -------------------------------------------------------------------


async def test_retry_with_same_key_replays_the_original(
    alice: httpx.AsyncClient, models: dict[str, uuid.UUID], sessions: Sessions
) -> None:
    headers = key()
    first = await alice.post(URL, json=body(models), headers=headers)
    # Same meaning, different key order: still the same request.
    reordered = {"models": body(models)["models"], "prompt": body(models)["prompt"]}
    second = await alice.post(URL, json=reordered, headers=headers)
    assert first.status_code == second.status_code == 201
    assert second.headers.get("Idempotent-Replayed") == "true"
    assert "Idempotent-Replayed" not in first.headers
    assert second.json()["execution"] == first.json()["execution"]
    assert await count(sessions, ExecutionRow) == 1
    assert await count(sessions, ExperimentRow) == 1


async def test_same_key_different_body_is_a_conflict(
    alice: httpx.AsyncClient, models: dict[str, uuid.UUID]
) -> None:
    headers = key()
    await alice.post(URL, json=body(models), headers=headers)
    response = await alice.post(URL, json=body(models, prompt="Something else"), headers=headers)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "idempotency_key_reused"


async def test_concurrent_double_submit_creates_one_execution(
    schema_at_head: str, models: dict[str, uuid.UUID], sessions: Sessions
) -> None:
    app = make_app(schema_at_head)
    headers = key()
    async with app.router.lifespan_context(app), await client_for(app, ALICE) as client:
        responses = await asyncio.gather(
            *(client.post(URL, json=body(models), headers=headers) for _ in range(5))
        )
    assert [r.status_code for r in responses] == [201] * 5
    assert len({r.json()["execution"]["id"] for r in responses}) == 1
    assert sum(r.headers.get("Idempotent-Replayed") == "true" for r in responses) == 4
    assert await count(sessions, ExecutionRow) == 1
    assert await count(sessions, ModelRunRow) == 2


async def test_keys_are_scoped_per_user(
    schema_at_head: str, models: dict[str, uuid.UUID], sessions: Sessions
) -> None:
    headers = {"Idempotency-Key": "shared-key"}
    for token in (ALICE, BOB):
        app = make_app(schema_at_head, token=token)
        async with app.router.lifespan_context(app), await client_for(app, token) as client:
            response = await client.post(URL, json=body(models), headers=headers)
        assert response.status_code == 201
        assert "Idempotent-Replayed" not in response.headers
    assert await count(sessions, ExecutionRow) == 2


async def test_run_requires_an_idempotency_key(
    alice: httpx.AsyncClient, models: dict[str, uuid.UUID]
) -> None:
    response = await alice.post(URL, json=body(models))
    assert response.status_code == 400
    assert "Idempotency-Key" in response.json()["error"]["message"]


# --- validation: nothing is written when anything is wrong -------------------------


@pytest.mark.parametrize(
    ("change", "expected_codes"),
    [
        (
            {"models": [{"model": "mock-slow", "settings": {"top_p": 0.5}}]},
            ["parameter_unsupported"],
        ),
        (
            {"models": [{"model": "mock-fast", "settings": {"temperature": 3}}]},
            ["parameter_out_of_range"],
        ),
        (
            {"models": [{"model": "mock-failing"}], "system_prompt": "Be kind."},
            ["system_prompt_unsupported"],
        ),
        ({"models": [{"model": "mock-fast"}, {"model": "mock-fast"}]}, ["model_duplicate"]),
        ({"models": [{"model": "missing"}]}, ["model_unknown"]),
        ({"prompt": "   "}, ["prompt_empty"]),
        (
            {
                "models": [
                    {"model": "mock-slow", "settings": {"top_p": 0.5}},
                    {"model": "mock-fast", "settings": {"temperature": 3}},
                ]
            },
            ["parameter_unsupported", "parameter_out_of_range"],  # all issues at once, per model
        ),
    ],
)
async def test_invalid_selection_is_rejected_and_nothing_is_saved(
    alice: httpx.AsyncClient,
    models: dict[str, uuid.UUID],
    sessions: Sessions,
    change: dict[str, Any],
    expected_codes: list[str],
) -> None:
    request = body(models)
    if "models" in change:
        request["models"] = [
            {
                "model_id": str(models.get(m["model"], uuid.uuid4())),
                **({"settings": m["settings"]} if "settings" in m else {}),
            }
            for m in change.pop("models")
        ]
    request.update(change)
    response = await alice.post(URL, json=request, headers=key())
    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "validation_failed"
    assert [d["code"] for d in error["details"]] == expected_codes
    assert await count(sessions, ExperimentRow) == 0
    assert await count(sessions, ExecutionRow) == 0


async def test_retired_model_cannot_run(
    alice: httpx.AsyncClient, models: dict[str, uuid.UUID], sessions: Sessions
) -> None:
    async with sessions() as session, session.begin():
        await session.execute(
            text("UPDATE models SET status = 'retired' WHERE provider_model_id = 'mock-fast'")
        )
    response = await alice.post(URL, json=body(models, "mock-fast"), headers=key())
    assert response.status_code == 422
    assert response.json()["error"]["details"][0]["code"] == "model_retired"


async def test_model_limit_is_configurable(
    schema_at_head: str, models: dict[str, uuid.UUID]
) -> None:
    app = make_app(schema_at_head, max_models_per_execution=1)
    async with app.router.lifespan_context(app), await client_for(app, ALICE) as client:
        response = await client.post(
            URL, json=body(models, "mock-fast", "mock-slow"), headers=key()
        )
    assert response.status_code == 422
    assert response.json()["error"]["details"][0]["code"] == "model_count"


async def test_mock_models_are_unknown_when_mock_is_disabled(
    schema_at_head: str, models: dict[str, uuid.UUID]
) -> None:
    app = make_app(schema_at_head, mock_provider_enabled=False)
    async with app.router.lifespan_context(app), await client_for(app, ALICE) as client:
        response = await client.post(URL, json=body(models, "mock-fast"), headers=key())
    assert response.status_code == 422
    assert response.json()["error"]["details"][0]["code"] == "model_unknown"


async def test_unknown_fields_are_rejected(
    alice: httpx.AsyncClient, models: dict[str, uuid.UUID]
) -> None:
    request = body(models)
    request["models"][0]["settings"] = {"temprature": 0.5}  # typo must not be silently ignored
    response = await alice.post(URL, json=request, headers=key())
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


async def test_requires_authentication(schema_at_head: str, models: dict[str, uuid.UUID]) -> None:
    app = make_app(schema_at_head)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        response = await client.post(URL, json=body(models), headers=key())
    assert response.status_code == 401


# --- abuse limits (step 4.8, TDD §9) --------------------------------------------------


async def limited(
    database_url: str, token: str = ALICE, **overrides: Any
) -> AsyncIterator[httpx.AsyncClient]:
    app = make_app(database_url, token=token, **overrides)
    async with app.router.lifespan_context(app), await client_for(app, token) as client:
        yield client


async def test_active_executions_are_capped_per_user(
    schema_at_head: str, models: dict[str, uuid.UUID], sessions: Sessions
) -> None:
    async for client in limited(schema_at_head, max_active_executions_per_user=3):
        # All at once: without the per-user lock, each would count before any commits.
        keys = [key() for _ in range(8)]
        responses = await asyncio.gather(
            *(client.post(URL, json=body(models), headers=k) for k in keys)
        )
        assert sorted(r.status_code for r in responses) == [201] * 3 + [429] * 5
        refused = next(r for r in responses if r.status_code == 429)
        assert refused.json()["error"]["code"] == "too_many_active_executions"
        assert await count(sessions, ExecutionRow) == 3
        assert await count(sessions, ExperimentRow) == 3  # a refusal leaves nothing behind

        # A retry of an accepted request still gets its result at the cap.
        accepted = next(i for i, r in enumerate(responses) if r.status_code == 201)
        again = await client.post(URL, json=body(models), headers=keys[accepted])
        assert again.status_code == 201
        assert again.headers["Idempotent-Replayed"] == "true"
        # Saving without running isn't execution, so it's allowed.
        draft = await client.post(URL, json=body(models, run=False))
        assert draft.status_code == 201

        async for bob in limited(schema_at_head, BOB, max_active_executions_per_user=3):
            assert (await bob.post(URL, json=body(models), headers=key())).status_code == 201

        async with sessions() as session, session.begin():
            await session.execute(
                text(
                    "UPDATE executions SET status = 'completed', completed_at = now(),"
                    " started_at = coalesce(started_at, now())"
                    " WHERE id = (SELECT id FROM executions WHERE user_id ="
                    " (SELECT id FROM users WHERE auth_subject = :s) LIMIT 1)"
                ),
                {"s": ALICE},
            )
        assert (await client.post(URL, json=body(models), headers=key())).status_code == 201


async def test_starts_are_rate_limited_per_user(
    schema_at_head: str, models: dict[str, uuid.UUID], sessions: Sessions
) -> None:
    async for client in limited(schema_at_head, experiment_starts_per_minute=2):
        for _ in range(2):
            assert (await client.post(URL, json=body(models, run=False))).status_code == 201
        refused = await client.post(URL, json=body(models, run=False))
        assert refused.status_code == 429
        assert refused.json()["error"]["code"] == "rate_limited"
        assert 1 <= int(refused.headers["Retry-After"]) <= 60
    assert await count(sessions, ExperimentRow) == 2


async def test_the_system_prompt_has_a_limit_too(
    schema_at_head: str, models: dict[str, uuid.UUID], sessions: Sessions
) -> None:
    async for client in limited(schema_at_head, max_prompt_chars=50):
        payload = body(models, "mock-fast", prompt="short", system_prompt="x" * 51)
        response = await client.post(URL, json=payload, headers=key())
        assert response.status_code == 422
        assert [d["code"] for d in response.json()["error"]["details"]] == [
            "system_prompt_too_long"
        ]
    assert await count(sessions, ExperimentRow) == 0
