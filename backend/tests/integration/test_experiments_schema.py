"""Step 2.3: the execution data model's integrity rules, proven against PostgreSQL.

Bad rows are written directly, bypassing application code: these tests show the
database itself refuses them.
"""

import asyncio
import hashlib
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.experiments import EventType
from app.infrastructure.persistence.repositories.events import append_event
from app.infrastructure.persistence.tables import (
    ExecutionEventRow,
    ExecutionRow,
    ExperimentModelConfigRow,
    ExperimentRow,
    ModelRow,
    ModelRunRow,
    UserRow,
)

pytestmark = pytest.mark.integration

Sessions = async_sessionmaker[AsyncSession]
FINGERPRINT = hashlib.sha256(b"request body").hexdigest()


# --- builders --------------------------------------------------------------------
# Each returns the new row's ID, committed, so tests read as a story.


async def add(sessions: Sessions, row: Any) -> uuid.UUID:
    async with sessions() as session:
        session.add(row)
        await session.commit()
        return row.id  # type: ignore[no-any-return]


async def user(sessions: Sessions, subject: str = "alice") -> uuid.UUID:
    return await add(sessions, UserRow(auth_subject=subject))


async def model(sessions: Sessions, model_id: str = "mock-fast") -> uuid.UUID:
    return await add(
        sessions,
        ModelRow(
            provider="mock",
            provider_model_id=model_id,
            display_name=model_id,
            status="active",
            capabilities={"streaming": True, "system_prompt": True},
        ),
    )


async def experiment(sessions: Sessions, user_id: uuid.UUID) -> uuid.UUID:
    return await add(sessions, ExperimentRow(user_id=user_id, name="Exp", prompt="Hello"))


def execution_row(experiment_id: uuid.UUID, user_id: uuid.UUID, **overrides: Any) -> ExecutionRow:
    values: dict[str, Any] = {
        "experiment_id": experiment_id,
        "user_id": user_id,
        "status": "queued",
        "idempotency_key": str(uuid.uuid4()),
        "request_fingerprint": FINGERPRINT,
        "prompt_snapshot": "Hello",
        "config_snapshot": {"models": []},
        **overrides,
    }
    return ExecutionRow(**values)


def run_row(execution_id: uuid.UUID, model_id: uuid.UUID, **overrides: Any) -> ModelRunRow:
    values: dict[str, Any] = {
        "execution_id": execution_id,
        "model_id": model_id,
        "position": 0,
        "provider": "mock",
        "provider_model_id": "mock-fast",
        "model_snapshot": {"display_name": "Mock Fast"},
        "status": "queued",
        **overrides,
    }
    return ModelRunRow(**values)


async def world(sessions: Sessions) -> dict[str, uuid.UUID]:
    """A user with one experiment, one execution and one queued run."""
    user_id = await user(sessions)
    model_id = await model(sessions)
    experiment_id = await experiment(sessions, user_id)
    execution_id = await add(sessions, execution_row(experiment_id, user_id))
    run_id = await add(sessions, run_row(execution_id, model_id))
    return {
        "user": user_id,
        "model": model_id,
        "experiment": experiment_id,
        "execution": execution_id,
        "run": run_id,
    }


async def rejected(sessions: Sessions, row: Any, constraint: str) -> None:
    async with sessions() as session:
        session.add(row)
        with pytest.raises(IntegrityError, match=constraint):
            await session.commit()


async def count(sessions: Sessions, table: Any) -> int:
    async with sessions() as session:
        return (await session.scalar(select(func.count()).select_from(table))) or 0


# --- ownership -------------------------------------------------------------------


async def test_execution_must_belong_to_experiment_owner(sessions: Sessions) -> None:
    w = await world(sessions)
    mallory = await user(sessions, "mallory")
    # Mallory's execution pointing at Alice's experiment: refused by the composite FK.
    await rejected(
        sessions, execution_row(w["experiment"], mallory), "fk_executions_experiment_owner"
    )


async def test_idempotency_key_is_unique_per_user(sessions: Sessions) -> None:
    w = await world(sessions)
    await add(sessions, execution_row(w["experiment"], w["user"], idempotency_key="k1"))
    await rejected(
        sessions,
        execution_row(w["experiment"], w["user"], idempotency_key="k1"),
        "uq_executions_user_idempotency_key",
    )
    # Another user may use the same key for their own experiment.
    bob = await user(sessions, "bob")
    bobs_experiment = await experiment(sessions, bob)
    await add(sessions, execution_row(bobs_experiment, bob, idempotency_key="k1"))


async def test_event_run_must_belong_to_the_same_execution(sessions: Sessions) -> None:
    w = await world(sessions)
    other_execution = await add(sessions, execution_row(w["experiment"], w["user"]))
    await rejected(
        sessions,
        ExecutionEventRow(
            execution_id=other_execution,
            sequence=1,
            model_run_id=w["run"],  # belongs to the first execution
            event_type="model_run.started",
        ),
        "fk_execution_events_model_run_same_execution",
    )


# --- lifecycle checks --------------------------------------------------------------


@pytest.mark.parametrize(
    ("overrides", "constraint"),
    [
        ({"status": "completed"}, "ck_executions_completed_iff_terminal"),
        ({"completed_at": func.now()}, "ck_executions_completed_iff_terminal"),
        ({"status": "running"}, "ck_executions_running_has_start"),
        ({"status": "paused"}, "ck_executions_status_valid"),
        ({"request_fingerprint": "abc"}, "ck_executions_request_fingerprint_sha256"),
        ({"event_seq": -1}, "ck_executions_event_seq_non_negative"),
    ],
)
async def test_execution_lifecycle_rules(
    sessions: Sessions, overrides: dict[str, Any], constraint: str
) -> None:
    w = await world(sessions)
    await rejected(sessions, execution_row(w["experiment"], w["user"], **overrides), constraint)


@pytest.mark.parametrize(
    ("overrides", "constraint"),
    [
        ({"status": "running", "started_at": func.now()}, "ck_model_runs_running_has_lease"),
        ({"status": "completed", "completed_at": func.now()}, "ck_model_runs_completed_has_output"),
        ({"status": "failed", "completed_at": func.now()}, "ck_model_runs_failed_has_error"),
        ({"status": "failed", "error_code": "x"}, "ck_model_runs_completed_iff_terminal"),
        ({"input_tokens": -1}, "ck_model_runs_input_tokens_non_negative"),
        ({"duration_ms": -5}, "ck_model_runs_duration_non_negative"),
        ({"provider": "acme"}, "ck_model_runs_provider_valid"),
    ],
)
async def test_model_run_lifecycle_rules(
    sessions: Sessions, overrides: dict[str, Any], constraint: str
) -> None:
    w = await world(sessions)
    second_model = await model(sessions, "mock-slow")
    await rejected(
        sessions, run_row(w["execution"], second_model, position=1, **overrides), constraint
    )


async def test_valid_terminal_run_with_unknown_usage(sessions: Sessions) -> None:
    w = await world(sessions)
    second_model = await model(sessions, "mock-slow")
    run_id = await add(
        sessions,
        run_row(
            w["execution"],
            second_model,
            position=1,
            status="completed",
            output="Hi",
            started_at=func.now(),
            completed_at=func.now(),
        ),
    )
    async with sessions() as session:
        tokens = await session.scalar(
            select(ModelRunRow.input_tokens).where(ModelRunRow.id == run_id)
        )
    assert tokens is None  # unknown usage stays NULL, never 0


async def test_one_run_per_model_and_position(sessions: Sessions) -> None:
    w = await world(sessions)
    await rejected(
        sessions, run_row(w["execution"], w["model"], position=1), "uq_model_runs_execution_model"
    )
    other = await model(sessions, "mock-slow")
    await rejected(
        sessions, run_row(w["execution"], other, position=0), "uq_model_runs_execution_position"
    )


async def test_experiment_config_selects_each_model_once(sessions: Sessions) -> None:
    w = await world(sessions)
    await add(
        sessions,
        ExperimentModelConfigRow(experiment_id=w["experiment"], model_id=w["model"], position=0),
    )
    await rejected(
        sessions,
        ExperimentModelConfigRow(experiment_id=w["experiment"], model_id=w["model"], position=1),
        "uq_experiment_model_configs_model",
    )


# --- events ----------------------------------------------------------------------


async def test_model_run_events_must_name_a_run(sessions: Sessions) -> None:
    w = await world(sessions)
    await rejected(
        sessions,
        ExecutionEventRow(execution_id=w["execution"], sequence=1, event_type="model_run.started"),
        "ck_execution_events_model_run_events_name_a_run",
    )
    await rejected(
        sessions,
        ExecutionEventRow(
            execution_id=w["execution"],
            sequence=1,
            model_run_id=w["run"],
            event_type="execution.accepted",
        ),
        "ck_execution_events_model_run_events_name_a_run",
    )


async def append(sessions: Sessions, execution_id: uuid.UUID, run_id: uuid.UUID) -> int:
    async with sessions() as session:
        sequence = await append_event(
            session,
            execution_id=execution_id,
            event_type=EventType.MODEL_RUN_DELTA,
            payload={"text": "x"},
            model_run_id=run_id,
        )
        await session.commit()
        return sequence


async def test_append_event_numbers_sequentially(sessions: Sessions) -> None:
    w = await world(sessions)
    async with sessions() as session:
        first = await append_event(
            session, execution_id=w["execution"], event_type=EventType.EXECUTION_ACCEPTED
        )
        second = await append_event(
            session,
            execution_id=w["execution"],
            event_type=EventType.MODEL_RUN_QUEUED,
            model_run_id=w["run"],
        )
        await session.commit()
    assert (first, second) == (1, 2)


async def test_concurrent_appends_are_gap_free(sessions: Sessions) -> None:
    w = await world(sessions)
    sequences = await asyncio.gather(
        *(append(sessions, w["execution"], w["run"]) for _ in range(20))
    )
    assert sorted(sequences) == list(range(1, 21))  # no gaps, no duplicates
    async with sessions() as session:
        stored = list(
            await session.scalars(
                select(ExecutionEventRow.sequence).order_by(ExecutionEventRow.sequence)
            )
        )
        counter = await session.scalar(
            select(ExecutionRow.event_seq).where(ExecutionRow.id == w["execution"])
        )
    assert stored == list(range(1, 21))
    assert counter == 20


async def test_second_writer_waits_for_first_to_commit(sessions: Sessions) -> None:
    """The property ADR-014 relies on: sequence N+1 can't commit before N."""
    w = await world(sessions)
    async with sessions() as first:
        assert (
            await append_event(
                first, execution_id=w["execution"], event_type=EventType.EXECUTION_ACCEPTED
            )
            == 1
        )
        second = asyncio.create_task(append(sessions, w["execution"], w["run"]))
        await asyncio.sleep(0.3)
        assert not second.done(), "second writer must block on the execution row lock"
        await first.commit()
    assert await second == 2


async def test_append_event_rejects_mismatched_run_argument(sessions: Sessions) -> None:
    w = await world(sessions)
    async with sessions() as session:
        with pytest.raises(ValueError, match="need a model_run_id"):
            await append_event(
                session, execution_id=w["execution"], event_type=EventType.MODEL_RUN_DELTA
            )
        with pytest.raises(ValueError, match="must not have"):
            await append_event(
                session,
                execution_id=w["execution"],
                event_type=EventType.EXECUTION_ACCEPTED,
                model_run_id=w["run"],
            )
        with pytest.raises(LookupError):
            await append_event(
                session, execution_id=uuid.uuid4(), event_type=EventType.EXECUTION_ACCEPTED
            )


# --- deletion ----------------------------------------------------------------------


async def _populated(sessions: Sessions) -> dict[str, uuid.UUID]:
    w = await world(sessions)
    await append(sessions, w["execution"], w["run"])
    await add(
        sessions,
        ExperimentModelConfigRow(experiment_id=w["experiment"], model_id=w["model"], position=0),
    )
    return w


DeleteFn = Callable[[AsyncSession, dict[str, uuid.UUID]], Awaitable[Any]]


@pytest.mark.parametrize(
    "delete",
    [
        lambda s, w: s.execute(
            text("DELETE FROM experiments WHERE id = :id"), {"id": w["experiment"]}
        ),
        lambda s, w: s.execute(text("DELETE FROM users WHERE id = :id"), {"id": w["user"]}),
    ],
    ids=["delete-experiment", "delete-user"],
)
async def test_deletion_cascades_to_everything_below(sessions: Sessions, delete: DeleteFn) -> None:
    w = await _populated(sessions)
    async with sessions() as session:
        await delete(session, w)
        await session.commit()
    for table in (ExecutionRow, ModelRunRow, ExecutionEventRow, ExperimentModelConfigRow):
        assert await count(sessions, table) == 0, table.__tablename__
    assert await count(sessions, ModelRow) == 1  # the catalogue is not user data


async def test_referenced_models_cannot_be_deleted(sessions: Sessions) -> None:
    w = await world(sessions)
    async with sessions() as session:
        with pytest.raises(IntegrityError, match="fk_model_runs_model_id_models"):
            await session.execute(text("DELETE FROM models WHERE id = :id"), {"id": w["model"]})
