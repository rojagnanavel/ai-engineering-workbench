"""Step 3.4: the worker claims, executes and settles runs, against PostgreSQL."""

import asyncio
import uuid
from dataclasses import replace

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.application.execute_run import (
    CompletedOutcome,
    CredentialSource,
    ExecutorConfig,
    LeaseLostError,
    RunExecutor,
)
from app.domain.providers import Provider
from app.infrastructure.persistence.repositories.runs import SqlRunQueue
from app.infrastructure.persistence.tables import ExecutionEventRow, ExecutionRow, ModelRunRow
from app.infrastructure.provider_adapters.mock import DEFAULT_SCRIPTS, MockAdapter, MockScript
from app.infrastructure.provider_adapters.registry import AdapterRegistry
from app.infrastructure.workers.credentials import StoredCredentialSource
from app.infrastructure.workers.runs import RunWorkSource
from tests.integration.test_start_experiment_api import (
    ALICE,
    URL,
    body,
    client_for,
    key,
    make_app,
)

pytestmark = pytest.mark.integration

Sessions = async_sessionmaker[AsyncSession]
CONFIG = ExecutorConfig(
    worker_id="test-worker",
    lease_seconds=30,
    run_timeout_seconds=5,
    flush_interval_seconds=0.1,
    flush_max_chars=2048,
)


async def no_sleep(_: float) -> None:
    await asyncio.sleep(0)


def adapters(**scripts: MockScript) -> AdapterRegistry:
    return AdapterRegistry(
        {Provider.MOCK: MockAdapter(scripts={**DEFAULT_SCRIPTS, **scripts}, sleep=no_sleep)}
    )


def worker(
    sessions: Sessions,
    registry: AdapterRegistry | None = None,
    config: ExecutorConfig = CONFIG,
    concurrency: int = 4,
    max_attempts: int = 3,
    credentials: CredentialSource | None = None,
) -> tuple[RunWorkSource, SqlRunQueue]:
    queue = SqlRunQueue(sessions, max_attempts=max_attempts)
    credentials = credentials or StoredCredentialSource(sessions, cipher=None)
    executor = RunExecutor(queue, registry or adapters(), credentials, config)
    source = RunWorkSource(
        queue, executor, config, concurrency=concurrency, reap_interval_seconds=0
    )
    return source, queue


async def drain(source: RunWorkSource) -> None:
    """Poll until the queue is empty and every claimed run has finished."""
    for _ in range(500):
        claimed = await source.poll()
        if claimed == 0 and source.in_flight == 0:
            break
        await asyncio.sleep(0.01)
    await source.close()


async def start(schema_at_head: str, models: dict[str, uuid.UUID], *names: str) -> uuid.UUID:
    app = make_app(schema_at_head)
    async with app.router.lifespan_context(app), await client_for(app, ALICE) as client:
        response: httpx.Response = await client.post(URL, json=body(models, *names), headers=key())
    assert response.status_code == 201, response.text
    return uuid.UUID(response.json()["execution"]["id"])


async def state(
    sessions: Sessions, execution_id: uuid.UUID
) -> tuple[ExecutionRow, list[ModelRunRow], list[ExecutionEventRow]]:
    async with sessions() as session:
        execution = await session.scalar(
            select(ExecutionRow).where(ExecutionRow.id == execution_id)
        )
        runs = list(
            await session.scalars(
                select(ModelRunRow)
                .where(ModelRunRow.execution_id == execution_id)
                .order_by(ModelRunRow.position)
            )
        )
        events = list(
            await session.scalars(
                select(ExecutionEventRow)
                .where(ExecutionEventRow.execution_id == execution_id)
                .order_by(ExecutionEventRow.sequence)
            )
        )
    assert execution is not None
    return execution, runs, events


def run_events(events: list[ExecutionEventRow], run: ModelRunRow) -> list[str]:
    return [e.event_type for e in events if e.model_run_id == run.id]


# --- the happy path ------------------------------------------------------------------------


async def test_runs_complete_and_events_tell_the_whole_story(
    schema_at_head: str, models: dict[str, uuid.UUID], sessions: Sessions
) -> None:
    execution_id = await start(schema_at_head, models, "mock-fast", "mock-slow")
    source, _ = worker(sessions)
    await drain(source)

    execution, runs, events = await state(sessions, execution_id)
    assert execution.status == "completed"
    assert execution.started_at is not None and execution.completed_at is not None
    assert [r.status for r in runs] == ["completed", "completed"]
    for run in runs:
        assert (
            run.submitted_at is not None
            and run.lease_owner is None
            and run.lease_expires_at is None
        )
        assert run.output and run.output.startswith(f"[{run.provider_model_id}]")
        assert run.input_tokens and run.output_tokens and run.finish_reason == "stop"
        assert run.duration_ms is not None and run.time_to_first_token_ms is not None
        kinds = run_events(events, run)
        assert kinds[:2] == ["model_run.queued", "model_run.started"]
        assert kinds[-1] == "model_run.completed"
        assert set(kinds[2:-1]) == {"model_run.delta"}
        # Replaying the deltas reproduces exactly the stored output.
        assert (
            "".join(
                e.payload["text"]
                for e in events
                if e.model_run_id == run.id and e.event_type == "model_run.delta"
            )
            == run.output
        )

    # Sequences are gap-free, and the execution's own completion is the last event.
    assert [e.sequence for e in events] == list(range(1, len(events) + 1))
    assert execution.event_seq == len(events)
    assert events[-1].event_type == "execution.completed"
    assert events[-1].payload == {"status": "completed"}


async def test_deltas_are_coalesced(
    schema_at_head: str, models: dict[str, uuid.UUID], sessions: Sessions
) -> None:
    """ADR-009: one event per flush, not per token. mock-fast streams 20 chunks."""
    batched = await start(schema_at_head, models, "mock-fast")
    source, _ = worker(sessions, config=replace(CONFIG, flush_interval_seconds=60))
    await drain(source)
    _, runs, events = await state(sessions, batched)
    assert (
        run_events(events, runs[0]).count("model_run.delta") == 1
    )  # everything in the final flush

    by_size = await start(schema_at_head, models, "mock-fast")
    source, _ = worker(
        sessions, config=replace(CONFIG, flush_interval_seconds=60, flush_max_chars=50)
    )
    await drain(source)
    _, runs, events = await state(sessions, by_size)
    deltas = [e for e in events if e.event_type == "model_run.delta"]
    assert 2 <= len(deltas) < 20  # the size cap forces flushes, still far fewer than chunks
    assert all(len(e.payload["text"]) <= 50 + 20 for e in deltas[:-1])


# --- failures stay contained -------------------------------------------------------------------


async def test_one_failure_does_not_affect_its_sibling(
    schema_at_head: str, models: dict[str, uuid.UUID], sessions: Sessions
) -> None:
    execution_id = await start(schema_at_head, models, "mock-fast", "mock-failing")
    source, _ = worker(sessions)
    await drain(source)

    execution, (fast, failing), events = await state(sessions, execution_id)
    assert execution.status == "partially_failed"
    assert fast.status == "completed"
    assert failing.status == "failed"
    assert failing.error_code == "provider_unavailable"
    assert failing.error is not None and failing.error["retryable"] is True
    assert failing.output  # partial output is kept (FR-08)
    assert run_events(events, failing)[-1] == "model_run.failed"
    # The live view gets the same timings a page refresh would load.
    failed_event = next(e for e in events if e.event_type == "model_run.failed")
    assert failing.duration_ms is not None and failing.time_to_first_token_ms is not None
    assert failed_event.payload["duration_ms"] == failing.duration_ms
    assert failed_event.payload["time_to_first_token_ms"] == failing.time_to_first_token_ms
    assert events[-1].payload == {"status": "partially_failed"}


async def test_a_stalled_provider_hits_the_time_limit(
    schema_at_head: str, models: dict[str, uuid.UUID], sessions: Sessions
) -> None:
    execution_id = await start(schema_at_head, models, "mock-timeout")
    registry = AdapterRegistry(
        {
            Provider.MOCK: MockAdapter(
                scripts={
                    "mock-timeout": replace(
                        DEFAULT_SCRIPTS["mock-timeout"], chunk_delay_seconds=0.01
                    )
                }
            )
        }
    )
    source, _ = worker(sessions, registry, config=replace(CONFIG, run_timeout_seconds=0.5))
    await drain(source)

    execution, (run,), _ = await state(sessions, execution_id)
    assert execution.status == "failed"
    assert run.error_code == "timeout"
    assert run.error is not None
    assert run.error["retryable"] is False  # submitted: retrying could bill twice
    assert run.error["diagnostics"] == {"limit_seconds": 0.5}
    assert run.output is not None and len(run.output.split()) == 6  # 3 chunks x 2 words, kept
    assert run.duration_ms is not None and run.duration_ms >= 500


async def test_a_provider_with_no_adapter_fails_cleanly(
    schema_at_head: str, models: dict[str, uuid.UUID], sessions: Sessions
) -> None:
    execution_id = await start(schema_at_head, models, "mock-fast")
    source, _ = worker(sessions, AdapterRegistry({}))  # e.g. mock disabled after queueing
    await drain(source)
    execution, (run,), _ = await state(sessions, execution_id)
    assert (execution.status, run.status, run.error_code) == (
        "failed",
        "failed",
        "provider_unavailable",
    )
    assert run.submitted_at is None  # never reached a provider


# --- claiming -------------------------------------------------------------------------------------


async def test_concurrent_claims_never_take_the_same_run(
    schema_at_head: str, models: dict[str, uuid.UUID], sessions: Sessions
) -> None:
    await start(schema_at_head, models, "mock-fast", "mock-slow", "mock-legacy")
    queue = SqlRunQueue(sessions)
    claims = await asyncio.gather(*(queue.claim(f"worker-{i}", 30) for i in range(10)))
    taken = [c for c in claims if c is not None]
    assert len(taken) == 3
    assert len({c.id for c in taken}) == 3
    async with sessions() as session:
        owners = set(await session.scalars(select(ModelRunRow.lease_owner)))
    assert len(owners) == 3 and None not in owners


async def test_a_claim_skips_a_run_another_worker_is_claiming(
    schema_at_head: str, models: dict[str, uuid.UUID], sessions: Sessions
) -> None:
    """SKIP LOCKED: a row locked by another worker's claim is passed over, not waited on.

    The test above can't prove this on its own: each claim's transaction is so
    short that the "concurrent" claims rarely overlap. Here one is held open.
    """
    await start(schema_at_head, models, "mock-fast", "mock-slow")
    queue = SqlRunQueue(sessions)
    async with sessions() as other_worker, other_worker.begin():
        oldest = await other_worker.scalar(
            select(ModelRunRow.id)
            .where(ModelRunRow.status == "queued")
            .order_by(ModelRunRow.created_at, ModelRunRow.id)
            .limit(1)
            .with_for_update()
        )
        # Without SKIP LOCKED this would block until the other transaction ends.
        claimed = await asyncio.wait_for(queue.claim("worker-b", 30), timeout=2)
        assert claimed is not None
        assert claimed.id != oldest


async def test_concurrency_limit_is_respected(
    schema_at_head: str, models: dict[str, uuid.UUID], sessions: Sessions
) -> None:
    await start(schema_at_head, models, "mock-fast", "mock-slow", "mock-legacy")
    source, _ = worker(
        sessions, AdapterRegistry({Provider.MOCK: MockAdapter()}), concurrency=2
    )  # real delays
    assert await source.poll() == 2
    assert source.in_flight == 2
    assert await source.poll() == 0  # no free slot, third run stays queued
    async with sessions() as session:
        statuses = sorted(await session.scalars(select(ModelRunRow.status)))
    assert statuses == ["queued", "running", "running"]
    await drain(source)


# --- recovery (ADR-014) ---------------------------------------------------------------


async def expire_leases(sessions: Sessions) -> None:
    async with sessions() as session, session.begin():
        await session.execute(
            text(
                "UPDATE model_runs SET lease_expires_at = now() - interval '1 second'"
                " WHERE status = 'running'"
            )
        )


async def test_expired_lease_before_submission_is_requeued_then_completes(
    schema_at_head: str, models: dict[str, uuid.UUID], sessions: Sessions
) -> None:
    execution_id = await start(schema_at_head, models, "mock-fast")
    queue = SqlRunQueue(sessions)
    assert await queue.claim("crashed-worker", 30) is not None  # claimed, never submitted
    await expire_leases(sessions)
    assert await queue.reap_expired() == 1

    _, (run,), events = await state(sessions, execution_id)
    assert run.status == "queued" and run.lease_owner is None and run.started_at is None
    assert events[-1].event_type == "model_run.queued"
    assert events[-1].payload == {"requeued": True, "reason": "lease_expired"}

    source, _ = worker(sessions)
    await drain(source)
    execution, (run,), _ = await state(sessions, execution_id)
    assert (execution.status, run.status, run.attempt_count) == ("completed", "completed", 2)


async def test_expired_lease_after_submission_is_never_resubmitted(
    schema_at_head: str, models: dict[str, uuid.UUID], sessions: Sessions
) -> None:
    execution_id = await start(schema_at_head, models, "mock-fast", "mock-slow")
    queue = SqlRunQueue(sessions)
    claimed = await queue.claim("crashed-worker", 30)
    assert claimed is not None
    await queue.mark_submitted(claimed, "crashed-worker")
    await expire_leases(sessions)
    assert await queue.reap_expired() == 1

    _, runs, _ = await state(sessions, execution_id)
    lost = next(r for r in runs if r.id == claimed.id)
    assert lost.status == "failed" and lost.error_code == "outcome_uncertain"
    assert lost.error is not None and lost.error["retryable"] is False

    source, _ = worker(sessions)
    await drain(source)  # the sibling still runs normally
    execution, runs, _ = await state(sessions, execution_id)
    assert sorted(r.status for r in runs) == ["completed", "failed"]
    assert execution.status == "partially_failed"


async def test_repeated_crashes_before_submission_give_up(
    schema_at_head: str, models: dict[str, uuid.UUID], sessions: Sessions
) -> None:
    execution_id = await start(schema_at_head, models, "mock-fast")
    queue = SqlRunQueue(sessions, max_attempts=2)
    for _ in range(2):
        assert await queue.claim("crashed-worker", 30) is not None
        await expire_leases(sessions)
        await queue.reap_expired()
    execution, (run,), _ = await state(sessions, execution_id)
    assert (run.status, run.error_code, run.attempt_count) == ("failed", "attempts_exhausted", 2)
    assert execution.status == "failed"


async def test_a_worker_that_lost_its_lease_cannot_overwrite_the_result(
    schema_at_head: str, models: dict[str, uuid.UUID], sessions: Sessions
) -> None:
    execution_id = await start(schema_at_head, models, "mock-fast")
    queue = SqlRunQueue(sessions)
    claimed = await queue.claim("slow-worker", 30)
    assert claimed is not None
    await queue.mark_submitted(claimed, "slow-worker")
    await expire_leases(sessions)
    await queue.reap_expired()  # settled as outcome_uncertain

    outcome = CompletedOutcome("late text", None, "stop", None, 1, 2)
    with pytest.raises(LeaseLostError):
        await queue.complete(claimed, "slow-worker", outcome)
    with pytest.raises(LeaseLostError):
        await queue.checkpoint(claimed, "slow-worker", "x", "x")
    _, (run,), _ = await state(sessions, execution_id)
    assert run.status == "failed" and run.output is None


async def test_shutdown_waits_for_in_flight_runs(
    schema_at_head: str, models: dict[str, uuid.UUID], sessions: Sessions
) -> None:
    execution_id = await start(schema_at_head, models, "mock-fast")
    scripts = {"mock-fast": replace(DEFAULT_SCRIPTS["mock-fast"], chunk_delay_seconds=0.005)}
    source, _ = worker(sessions, AdapterRegistry({Provider.MOCK: MockAdapter(scripts=scripts)}))
    assert await source.poll() == 1
    await source.close()  # what the worker does after SIGTERM
    _, (run,), _ = await state(sessions, execution_id)
    assert run.status == "completed"
