"""Step 3.5: GET executions and experiments, against PostgreSQL."""

import asyncio
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import AsyncExitStack, contextmanager
from dataclasses import replace
from typing import Any

import httpx
import pytest
from sqlalchemy import Engine, event, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.providers import Provider
from app.infrastructure.persistence.tables import ExecutionEventRow
from app.infrastructure.provider_adapters.mock import DEFAULT_SCRIPTS, MockAdapter
from app.infrastructure.provider_adapters.registry import AdapterRegistry
from tests.integration.test_start_experiment_api import (
    ALICE,
    BOB,
    URL,
    body,
    client_for,
    key,
    make_app,
)
from tests.integration.test_worker_execution import CONFIG, drain, worker

pytestmark = pytest.mark.integration

Sessions = async_sessionmaker[AsyncSession]


@pytest.fixture
async def apps(
    schema_at_head: str, models: dict[str, uuid.UUID]
) -> AsyncIterator[dict[str, httpx.AsyncClient]]:
    async with AsyncExitStack() as stack:
        clients: dict[str, httpx.AsyncClient] = {}
        for token in (ALICE, BOB):
            app = make_app(schema_at_head, token=token)
            await stack.enter_async_context(app.router.lifespan_context(app))
            clients[token] = await stack.enter_async_context(await client_for(app, token))
        yield clients


async def post(
    client: httpx.AsyncClient, models: dict[str, uuid.UUID], *names: str, **extra: Any
) -> dict[str, Any]:
    response = await client.post(URL, json=body(models, *names, **extra), headers=key())
    assert response.status_code == 201, response.text
    data: dict[str, Any] = response.json()
    if data["execution"]:
        assert response.headers["Location"] == f"/api/v1/executions/{data['execution']['id']}"
    return data


# --- execution detail -------------------------------------------------------------------


async def test_queued_execution(
    apps: dict[str, httpx.AsyncClient], models: dict[str, uuid.UUID]
) -> None:
    created = await post(apps[ALICE], models, "mock-fast", "mock-slow")
    response = await apps[ALICE].get(f"/api/v1/executions/{created['execution']['id']}")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "queued"
    assert data["experiment"] == created["experiment"]
    assert data["prompt"] == body(models)["prompt"]
    assert data["last_event_sequence"] == 3  # accepted + 2 x queued
    assert [
        (r["position"], r["model"]["display_name"], r["status"], r["output"]) for r in data["runs"]
    ] == [
        (0, "Mock Fast", "queued", None),
        (1, "Mock Slow", "queued", None),
    ]
    assert data["runs"][0]["usage"] == {
        "input_tokens": None,
        "output_tokens": None,
    }  # unknown, not 0


async def test_finished_execution_shows_results_and_safe_errors(
    apps: dict[str, httpx.AsyncClient], models: dict[str, uuid.UUID], sessions: Sessions
) -> None:
    created = await post(apps[ALICE], models, "mock-fast", "mock-failing")
    source, _ = worker(sessions)
    await drain(source)

    data = (await apps[ALICE].get(f"/api/v1/executions/{created['execution']['id']}")).json()
    assert data["status"] == "partially_failed"
    assert data["completed_at"] is not None
    fast, failing = data["runs"]
    assert fast["status"] == "completed" and fast["output"] and fast["finish_reason"] == "stop"
    assert fast["usage"]["output_tokens"] == 40
    assert fast["timing"]["duration_ms"] is not None
    assert fast["settings"] == {"temperature": 1.0, "top_p": 1.0, "max_output_tokens": 512}
    assert failing["status"] == "failed" and failing["output"]  # partial output kept
    assert failing["error"]["code"] == "provider_unavailable"
    assert failing["error"]["retryable"] is True
    assert "diagnostics" not in failing["error"]  # internal detail stays server-side

    async with sessions() as session:
        events = await session.scalar(
            text("SELECT count(*) FROM execution_events WHERE execution_id = :id"),
            {"id": created["execution"]["id"]},
        )
    assert data["last_event_sequence"] == events


async def test_run_keeps_the_model_name_it_ran_with(
    apps: dict[str, httpx.AsyncClient], models: dict[str, uuid.UUID], sessions: Sessions
) -> None:
    created = await post(apps[ALICE], models, "mock-fast")
    async with sessions() as session, session.begin():
        await session.execute(
            text("UPDATE models SET display_name = 'Renamed' WHERE provider_model_id = 'mock-fast'")
        )
    data = (await apps[ALICE].get(f"/api/v1/executions/{created['execution']['id']}")).json()
    assert data["runs"][0]["model"]["display_name"] == "Mock Fast"  # from the run's snapshot


async def test_loaded_output_and_sequence_always_agree_mid_stream(
    apps: dict[str, httpx.AsyncClient], models: dict[str, uuid.UUID], sessions: Sessions
) -> None:
    """The output a client loads must equal the deltas up to last_event_sequence.

    Otherwise resuming the stream "after N" would duplicate or drop text (step 3.6).
    """
    created = await post(apps[ALICE], models, "mock-fast")
    execution_id = created["execution"]["id"]
    scripts = {"mock-fast": replace(DEFAULT_SCRIPTS["mock-fast"], chunk_delay_seconds=0.01)}
    # Flush after every chunk: as many checkpoints as possible to read between.
    source, _ = worker(
        sessions,
        AdapterRegistry({Provider.MOCK: MockAdapter(scripts=scripts)}),
        config=replace(CONFIG, flush_interval_seconds=0),
    )
    assert await source.poll() == 1
    checked = 0
    while source.in_flight:
        data = (await apps[ALICE].get(f"/api/v1/executions/{execution_id}")).json()
        async with sessions() as session:
            deltas = await session.scalars(
                select(ExecutionEventRow.payload)
                .where(
                    ExecutionEventRow.execution_id == uuid.UUID(execution_id),
                    ExecutionEventRow.event_type == "model_run.delta",
                    ExecutionEventRow.sequence <= data["last_event_sequence"],
                )
                .order_by(ExecutionEventRow.sequence)
            )
            replayed = "".join(p["text"] for p in deltas)
        assert (data["runs"][0]["output"] or "") == replayed
        checked += 1
        await asyncio.sleep(0.005)
    await source.close()
    assert checked >= 3


# --- experiments ------------------------------------------------------------------------------


async def test_experiment_list_shows_latest_execution(
    apps: dict[str, httpx.AsyncClient], models: dict[str, uuid.UUID]
) -> None:
    first = await post(apps[ALICE], models, "mock-fast", name="First")
    draft = await post(apps[ALICE], models, "mock-fast", "mock-slow", name="Draft", run=False)
    response = await apps[ALICE].get("/api/v1/experiments")
    assert response.status_code == 200
    items = response.json()["items"]
    assert [i["name"] for i in items] == ["Draft", "First"]  # most recently updated first
    assert items[0]["latest_execution"] is None and items[0]["model_count"] == 2
    assert items[1]["latest_execution"]["id"] == first["execution"]["id"]
    assert items[1]["latest_execution"]["status"] == "queued"
    assert draft["execution"] is None

    limited = (await apps[ALICE].get("/api/v1/experiments", params={"limit": 1})).json()["items"]
    assert len(limited) == 1
    assert (await apps[ALICE].get("/api/v1/experiments", params={"limit": 0})).status_code == 422


async def test_experiment_detail(
    apps: dict[str, httpx.AsyncClient], models: dict[str, uuid.UUID]
) -> None:
    created = await post(apps[ALICE], models, "mock-slow", "mock-fast", system_prompt="Be brief.")
    response = await apps[ALICE].get(f"/api/v1/experiments/{created['experiment']['id']}")
    assert response.status_code == 200
    data = response.json()
    assert data["system_prompt"] == "Be brief."
    assert [(m["model_id"], m["position"]) for m in data["models"]] == [
        (str(models["mock-slow"]), 0),
        (str(models["mock-fast"]), 1),
    ]
    assert data["models"][0]["settings"]["temperature"] == 0.7  # effective, defaults made explicit
    assert [e["id"] for e in data["executions"]] == [created["execution"]["id"]]


# --- isolation ----------------------------------------------------------------------------------


@contextmanager
def captured_sql(target: type[Engine]) -> Iterator[list[str]]:
    statements: list[str] = []

    def capture(conn: object, cursor: object, statement: str, *args: object) -> None:
        statements.append(" ".join(statement.split()))

    event.listen(target, "before_cursor_execute", capture)
    try:
        yield statements
    finally:
        event.remove(target, "before_cursor_execute", capture)


def without_request_id(response: httpx.Response) -> dict[str, Any]:
    return {k: v for k, v in response.json()["error"].items() if k != "request_id"}


async def test_another_users_data_is_indistinguishable_from_missing(
    apps: dict[str, httpx.AsyncClient], models: dict[str, uuid.UUID]
) -> None:
    created = await post(apps[ALICE], models, "mock-fast")
    bob = apps[BOB]
    for path in (
        f"/api/v1/executions/{created['execution']['id']}",
        f"/api/v1/experiments/{created['experiment']['id']}",
    ):
        theirs = await bob.get(path)
        missing = await bob.get(path.rsplit("/", 1)[0] + f"/{uuid.uuid4()}")
        assert theirs.status_code == missing.status_code == 404
        assert without_request_id(theirs) == without_request_id(missing)
    assert (await bob.get("/api/v1/experiments")).json() == {"items": []}


async def test_reads_require_authentication(schema_at_head: str) -> None:
    app = make_app(schema_at_head)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as anonymous,
    ):
        for path in (
            "/api/v1/experiments",
            f"/api/v1/experiments/{uuid.uuid4()}",
            f"/api/v1/executions/{uuid.uuid4()}",
        ):
            assert (await anonymous.get(path)).status_code == 401


async def test_every_read_of_executions_is_scoped_by_owner(
    apps: dict[str, httpx.AsyncClient], models: dict[str, uuid.UUID]
) -> None:
    """Tripwire, as for experiments in step 2.4: every SELECT on executions filters by owner."""
    created = await post(apps[ALICE], models, "mock-fast")
    with captured_sql(Engine) as statements:  # every engine, incl. the app's own
        client = apps[ALICE]
        await client.get(f"/api/v1/executions/{created['execution']['id']}")
        await client.get("/api/v1/experiments")
        await client.get(f"/api/v1/experiments/{created['experiment']['id']}")
    touching = [sql for sql in statements if sql.startswith("SELECT") and "FROM executions" in sql]
    assert len(touching) >= 3
    for sql in touching:
        assert "executions.user_id = " in sql, f"unscoped query: {sql}"
