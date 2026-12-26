"""Step 4.8: every API route, checked for sign-in and ownership (TDD §9 "Test cross-account
access attempts for every owned resource").

ROUTES must list every /api/v1 route. A new route fails the first test until someone
decides what it exposes, and is then covered by the others automatically.
"""

import base64
import os
import uuid
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from dataclasses import dataclass
from enum import Enum
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.infrastructure.persistence.repositories.execution_reads import SqlExecutionReader
from tests.integration.test_start_experiment_api import ALICE, BOB, body, client_for, key, make_app

pytestmark = pytest.mark.integration

Sessions = async_sessionmaker[AsyncSession]
MASTER_KEYS = f"1:{base64.b64encode(os.urandom(32)).decode()}"
ALICE_KEY = "mock-alice-access-key-ALIC"


class Kind(Enum):
    BY_ID = "names one user's resource by id"
    OWN = "returns or changes only the caller's own data"
    SHARED = "the same for every signed-in user"


ROUTES: dict[tuple[str, str], Kind] = {
    ("GET", "/api/v1/models"): Kind.SHARED,
    ("GET", "/api/v1/experiments"): Kind.OWN,
    ("POST", "/api/v1/experiments"): Kind.OWN,
    ("GET", "/api/v1/experiments/{experiment_id}"): Kind.BY_ID,
    ("GET", "/api/v1/executions/{execution_id}"): Kind.BY_ID,
    ("GET", "/api/v1/executions/{execution_id}/events"): Kind.BY_ID,
    ("GET", "/api/v1/providers"): Kind.OWN,
    ("GET", "/api/v1/providers/{provider}/connection"): Kind.OWN,
    ("PUT", "/api/v1/providers/{provider}/connection"): Kind.OWN,
    ("DELETE", "/api/v1/providers/{provider}/connection"): Kind.OWN,
}
BY_ID = [route for route, kind in ROUTES.items() if kind is Kind.BY_ID]


def test_every_api_route_is_classified(schema_at_head: str) -> None:
    spec = make_app(schema_at_head).openapi()
    actual = {
        (method.upper(), path)
        for path, operations in spec["paths"].items()
        for method in operations
        if not path.startswith("/health")
    }
    assert actual == set(ROUTES)


def app_for(database_url: str, token: str) -> FastAPI:
    return make_app(database_url, token=token, credential_master_keys=MASTER_KEYS)


@dataclass
class World:
    alice: httpx.AsyncClient
    bob: httpx.AsyncClient
    ids: dict[str, str]  # Alice's


@pytest.fixture
async def world(
    schema_at_head: str, models: dict[str, uuid.UUID], sessions: Sessions
) -> AsyncIterator[World]:
    async with AsyncExitStack() as stack:
        clients = []
        for token in (ALICE, BOB):
            app = app_for(schema_at_head, token)
            await stack.enter_async_context(app.router.lifespan_context(app))
            clients.append(await stack.enter_async_context(await client_for(app, token)))
        alice, bob = clients
        created = await alice.post("/api/v1/experiments", json=body(models), headers=key())
        assert created.status_code == 201, created.text
        stored = await alice.put("/api/v1/providers/mock/connection", json={"api_key": ALICE_KEY})
        assert stored.status_code == 201, stored.text
        yield World(
            alice,
            bob,
            {
                "experiment_id": created.json()["experiment"]["id"],
                "execution_id": created.json()["execution"]["id"],
                "provider": "mock",
            },
        )


def comparable(response: httpx.Response) -> dict[str, Any]:
    return {k: v for k, v in response.json()["error"].items() if k != "request_id"}


@pytest.mark.parametrize(("method", "path"), list(ROUTES))
@pytest.mark.parametrize("header", [None, "Bearer wrong-token", "Basic abc"])
async def test_no_route_answers_without_a_valid_sign_in(
    world: World, method: str, path: str, header: str | None
) -> None:
    del world.alice.headers["Authorization"]
    response = await world.alice.request(
        method,
        path.format(**world.ids),
        json={} if method in {"POST", "PUT"} else None,
        headers={"Authorization": header} if header else {},
    )
    # 401 even though the POST/PUT body is invalid: an anonymous caller learns nothing.
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthenticated"


@pytest.mark.parametrize(("method", "path"), BY_ID)
async def test_another_users_id_looks_exactly_like_a_missing_one(
    world: World, method: str, path: str
) -> None:
    theirs = await world.bob.request(method, path.format(**world.ids))
    random_ids = {name: str(uuid.uuid4()) for name in world.ids}
    missing = await world.bob.request(method, path.format(**random_ids))
    assert theirs.status_code == missing.status_code == 404
    assert comparable(theirs) == comparable(missing)


async def test_lists_and_connections_show_only_your_own(world: World) -> None:
    assert (await world.bob.get("/api/v1/experiments")).json() == {"items": []}
    providers = await world.bob.get("/api/v1/providers")
    assert [p["connection"] for p in providers.json()["providers"]] == [None]
    assert ALICE_KEY[-4:] not in providers.text
    assert (await world.bob.get("/api/v1/providers/mock/connection")).status_code == 404


async def test_changing_your_own_key_never_touches_someone_elses(world: World) -> None:
    url = "/api/v1/providers/mock/connection"
    before = (await world.alice.get(url)).json()
    assert (await world.bob.delete(url)).status_code == 404
    assert (await world.bob.put(url, json={"api_key": "mock-bob-key-BOBB"})).status_code == 201
    assert (await world.bob.delete(url)).status_code == 204
    assert (await world.alice.get(url)).json() == before


async def test_a_user_id_in_the_request_is_never_trusted(
    world: World, models: dict[str, uuid.UUID], sessions: Sessions
) -> None:
    async with sessions() as session:
        alice_id = await session.scalar(
            text("SELECT id FROM users WHERE auth_subject = :s"), {"s": ALICE}
        )
    for field in ("user_id", "owner_id"):
        response = await world.bob.post(
            "/api/v1/experiments",
            json={**body(models), field: str(alice_id)},
            headers=key(),
        )
        assert response.status_code == 422
    created = await world.bob.post(
        f"/api/v1/experiments?user_id={alice_id}",
        json=body(models),
        headers={**key(), "X-User-ID": str(alice_id)},
    )
    assert created.status_code == 201
    alices = (await world.alice.get("/api/v1/experiments")).json()["items"]
    assert [e["id"] for e in alices] == [world.ids["experiment_id"]]


async def test_the_repository_checks_ownership_itself(world: World, sessions: Sessions) -> None:
    """The routes check first, so a missing filter here would go unnoticed until
    some new caller trusted it (TDD §9: every repository operation)."""
    experiment = uuid.UUID(world.ids["experiment_id"])
    execution = uuid.UUID(world.ids["execution_id"])
    await world.bob.get("/api/v1/experiments")  # creates Bob's user row
    async with sessions() as session:
        rows = await session.execute(text("SELECT auth_subject, id FROM users"))
        users = {subject: user_id for subject, user_id in rows.all()}

        async def everything(owner: str) -> list[Any]:
            reader = SqlExecutionReader(session, users[owner])
            return [
                await reader.position(execution),
                await reader.events_after(execution, 0, 100),
                await reader.latest_by_experiment([experiment]),
                await reader.list_for_experiment(experiment),
            ]

        assert all(await everything(ALICE))  # the calls do find the data...
        assert not any(await everything(BOB))  # ...but only for its owner
