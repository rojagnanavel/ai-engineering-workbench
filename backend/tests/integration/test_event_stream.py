"""Step 3.6: the SSE event stream, served by a real uvicorn server (true streaming)."""

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.infrastructure.events.notifier import ExecutionNotifier
from tests.integration.test_start_experiment_api import ALICE, BOB, URL, body, key, make_app
from tests.integration.test_worker_execution import drain, worker

pytestmark = pytest.mark.integration

Sessions = async_sessionmaker[AsyncSession]


@dataclass
class Server:
    app: FastAPI
    base_url: str

    def client(self, token: str | None = ALICE) -> httpx.AsyncClient:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return httpx.AsyncClient(base_url=self.base_url, headers=headers, timeout=30)


@asynccontextmanager
async def serve(database_url: str, token: str = ALICE, **overrides: Any) -> AsyncIterator[Server]:
    app = make_app(database_url, token=token, **overrides)
    config = uvicorn.Config(app, host="127.0.0.1", port=0, lifespan="on", log_level="warning")
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    while not server.started:  # noqa: ASYNC110  (uvicorn exposes only a flag)
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    notifier: ExecutionNotifier = app.state.notifier
    await asyncio.wait_for(notifier.connected.wait(), 5)
    try:
        yield Server(app, f"http://127.0.0.1:{port}")
    finally:
        server.should_exit = True
        await task


@dataclass
class Stream:
    status_code: int
    retry: int | None = None
    events: list[dict[str, Any]] = field(default_factory=list)
    ids: list[int] = field(default_factory=list)
    comments: list[str] = field(default_factory=list)
    content_type: str = ""


async def read_stream(
    client: httpx.AsyncClient,
    execution_id: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    stop_when: Callable[[Stream], bool] | None = None,
) -> Stream:
    """Read SSE frames until the server closes the stream (or stop_when is true)."""
    async with client.stream(
        "GET", f"/api/v1/executions/{execution_id}/events", headers=headers, params=params
    ) as response:
        result = Stream(response.status_code, content_type=response.headers.get("content-type", ""))
        if response.status_code != 200:
            await response.aread()
            result.events.append(response.json())
            return result
        frame: dict[str, str] = {}
        async for line in response.aiter_lines():
            if line.startswith(":"):
                result.comments.append(line)
            elif line.startswith("retry: "):
                result.retry = int(line.removeprefix("retry: "))
            elif line == "":
                if "data" in frame:
                    result.ids.append(int(frame["id"]))
                    result.events.append(json.loads(frame["data"]))
                    assert frame["event"] == result.events[-1]["type"]
                frame = {}
            else:
                name, _, value = line.partition(": ")
                frame[name] = value
            if stop_when and stop_when(result):
                break
    return result


async def start(server: Server, models: dict[str, uuid.UUID], *names: str) -> str:
    async with server.client() as client:
        response = await client.post(URL, json=body(models, *names), headers=key())
    assert response.status_code == 201, response.text
    return str(response.json()["execution"]["id"])


# --- replay --------------------------------------------------------------------------------


async def test_finished_execution_replays_everything_then_closes(
    schema_at_head: str, models: dict[str, uuid.UUID], sessions: Sessions
) -> None:
    async with serve(schema_at_head) as server:
        execution_id = await start(server, models, "mock-fast", "mock-failing")
        await drain(worker(sessions)[0])
        async with server.client() as client:
            stream = await read_stream(client, execution_id)
            detail = (await client.get(f"/api/v1/executions/{execution_id}")).json()

    assert stream.status_code == 200 and stream.content_type.startswith("text/event-stream")
    assert stream.retry == 3000
    assert stream.ids == list(range(1, detail["last_event_sequence"] + 1))
    assert [e["sequence"] for e in stream.events] == stream.ids
    assert stream.events[0]["type"] == "execution.accepted"
    assert stream.events[-1] == {
        **stream.events[-1],
        "type": "execution.completed",
        "payload": {"status": "partially_failed"},
    }
    failed = next(e for e in stream.events if e["type"] == "model_run.failed")
    assert failed["payload"]["error"]["code"] == "provider_unavailable"
    assert "diagnostics" not in failed["payload"]["error"]  # same rule as GET /executions
    # Replaying deltas per run reproduces each stored output.
    for run in detail["runs"]:
        text_ = "".join(
            e["payload"]["text"]
            for e in stream.events
            if e["type"] == "model_run.delta" and e["model_run_id"] == run["id"]
        )
        assert text_ == run["output"]


async def test_resume_after_a_sequence(
    schema_at_head: str, models: dict[str, uuid.UUID], sessions: Sessions
) -> None:
    async with serve(schema_at_head) as server:
        execution_id = await start(server, models, "mock-fast")
        await drain(worker(sessions)[0])
        async with server.client() as client:
            full = await read_stream(client, execution_id)
            by_header = await read_stream(client, execution_id, headers={"Last-Event-ID": "3"})
            by_query = await read_stream(client, execution_id, params={"after": 5})
            both = await read_stream(
                client, execution_id, headers={"Last-Event-ID": "4"}, params={"after": 1}
            )
            at_end = await read_stream(
                client, execution_id, headers={"Last-Event-ID": str(full.ids[-1])}
            )
            bad = await read_stream(client, execution_id, headers={"Last-Event-ID": "abc"})

    assert by_header.ids == full.ids[3:]
    assert by_query.ids == full.ids[5:]
    assert both.ids == full.ids[4:]  # the header (set by the browser on reconnect) wins
    assert at_end.status_code == 200 and at_end.ids == []  # nothing left: closes at once
    assert bad.status_code == 400


# --- live -------------------------------------------------------------------------------------


async def test_live_stream_delivers_as_the_worker_writes(
    schema_at_head: str, models: dict[str, uuid.UUID], sessions: Sessions
) -> None:
    """Fallback polling set to 30 s: only NOTIFY can make this finish quickly."""
    async with serve(
        schema_at_head, sse_poll_interval_seconds=30, sse_heartbeat_seconds=60
    ) as server:
        execution_id = await start(server, models, "mock-fast", "mock-slow")
        async with server.client() as client:
            reading = asyncio.create_task(read_stream(client, execution_id))
            await asyncio.sleep(0.3)  # the stream is open and idle, waiting
            started = time.monotonic()
            await drain(worker(sessions)[0])
            stream = await asyncio.wait_for(reading, 10)
            elapsed = time.monotonic() - started
            detail = (await client.get(f"/api/v1/executions/{execution_id}")).json()

    assert elapsed < 5, f"stream lagged {elapsed:.1f}s: NOTIFY wake-ups not working"
    assert stream.ids == list(range(1, detail["last_event_sequence"] + 1))  # no gap, no repeat
    assert stream.events[-1]["type"] == "execution.completed"
    assert sum(e["type"] == "model_run.delta" for e in stream.events) >= 2


async def test_polling_fallback_when_the_listener_is_down(
    schema_at_head: str, models: dict[str, uuid.UUID], sessions: Sessions
) -> None:
    async with serve(schema_at_head, sse_poll_interval_seconds=0.2) as server:
        await server.app.state.notifier.stop()  # no LISTEN connection at all
        execution_id = await start(server, models, "mock-fast")
        async with server.client() as client:
            reading = asyncio.create_task(read_stream(client, execution_id))
            await drain(worker(sessions)[0])
            stream = await asyncio.wait_for(reading, 10)
    assert stream.events[-1]["type"] == "execution.completed"


async def test_listener_reconnects_after_losing_its_connection(
    schema_at_head: str, models: dict[str, uuid.UUID], sessions: Sessions
) -> None:
    async with serve(schema_at_head, sse_poll_interval_seconds=30) as server:
        notifier: ExecutionNotifier = server.app.state.notifier
        async with sessions() as session, session.begin():
            killed = await session.scalar(
                text(
                    "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity"
                    " WHERE pid <> pg_backend_pid() AND query LIKE 'LISTEN%'"
                )
            )
        assert killed == 1
        await asyncio.sleep(0.2)
        await asyncio.wait_for(notifier.connected.wait(), 10)  # back, after backoff

        execution_id = await start(server, models, "mock-fast")
        async with server.client() as client:
            reading = asyncio.create_task(read_stream(client, execution_id))
            await asyncio.sleep(0.3)
            await drain(worker(sessions)[0])
            stream = await asyncio.wait_for(reading, 5)  # fast again: wake-ups work
    assert stream.events[-1]["type"] == "execution.completed"


# --- idle behaviour -----------------------------------------------------------------------------


async def test_idle_stream_sends_heartbeats_and_holds_no_db_connection(
    schema_at_head: str, models: dict[str, uuid.UUID]
) -> None:
    async with serve(
        schema_at_head, sse_heartbeat_seconds=0.2, sse_poll_interval_seconds=0.1
    ) as server:
        execution_id = await start(server, models, "mock-fast")  # no worker: stays queued
        async with server.client() as client:
            reading = asyncio.create_task(
                read_stream(client, execution_id, stop_when=lambda s: len(s.comments) >= 2)
            )
            await asyncio.sleep(0.15)
            idle_connections = []
            for _ in range(5):
                idle_connections.append(server.app.state.db_engine.pool.checkedout())
                await asyncio.sleep(0.03)
            stream = await asyncio.wait_for(reading, 5)
    assert stream.comments[:2] == [": keep-alive", ": keep-alive"]
    assert stream.ids == [1, 2]  # accepted + queued, then nothing new
    # Between reads the stream holds no pooled connection (ADR-009).
    assert 0 in idle_connections


async def test_stream_ends_at_max_duration(
    schema_at_head: str, models: dict[str, uuid.UUID]
) -> None:
    async with serve(
        schema_at_head, sse_max_duration_seconds=0.3, sse_poll_interval_seconds=0.1
    ) as server:
        execution_id = await start(server, models, "mock-fast")
        async with server.client() as client:
            started = time.monotonic()
            stream = await asyncio.wait_for(read_stream(client, execution_id), 5)
    assert stream.ids == [1, 2]
    assert time.monotonic() - started < 2  # closed; the client reconnects with Last-Event-ID


# --- access ---------------------------------------------------------------------------------------


async def test_stream_access_rules(schema_at_head: str, models: dict[str, uuid.UUID]) -> None:
    async with (
        serve(schema_at_head) as alice_server,
        serve(schema_at_head, token=BOB) as bob_server,
    ):
        execution_id = await start(alice_server, models, "mock-fast")
        async with bob_server.client(BOB) as bob, alice_server.client(None) as anonymous:
            theirs = await read_stream(bob, execution_id)
            missing = await read_stream(bob, str(uuid.uuid4()))
            unauthenticated = await read_stream(anonymous, execution_id)
    assert theirs.status_code == missing.status_code == 404
    assert theirs.events[0]["error"]["code"] == missing.events[0]["error"]["code"] == "not_found"
    assert unauthenticated.status_code == 401
