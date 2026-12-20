"""Step 2.4: saving and reading experiments, strictly per owner (TDD §4)."""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.domain.experiments import ExperimentDraft, ModelSelection, UnknownModelError
from app.infrastructure.persistence.repositories.experiments import SqlExperimentRepository
from app.infrastructure.persistence.repositories.users import SqlUserRepository
from app.infrastructure.persistence.tables import ExperimentModelConfigRow, ModelRow

pytestmark = pytest.mark.integration

Sessions = async_sessionmaker[AsyncSession]


async def make_user(sessions: Sessions, subject: str) -> uuid.UUID:
    async with sessions() as session:
        user = await SqlUserRepository(session).get_or_create_by_subject(subject)
        await session.commit()
        return user.id


async def make_models(sessions: Sessions, *names: str) -> list[uuid.UUID]:
    async with sessions() as session:
        rows = [
            ModelRow(
                provider="mock",
                provider_model_id=name,
                display_name=name,
                status="active",
                capabilities={"streaming": True, "system_prompt": True},
            )
            for name in names
        ]
        session.add_all(rows)
        await session.commit()
        return [row.id for row in rows]


def draft(*model_ids: uuid.UUID, name: str = "Compare tones") -> ExperimentDraft:
    return ExperimentDraft(
        name=name,
        prompt="Write a haiku about databases.",
        system_prompt="Be concise.",
        models=[
            ModelSelection(model_id, {"temperature": 0.2 * i})
            for i, model_id in enumerate(model_ids)
        ],
    )


async def save(sessions: Sessions, owner: uuid.UUID, new: ExperimentDraft) -> uuid.UUID:
    async with sessions() as session:
        experiment = await SqlExperimentRepository(session, owner).add(new)
        await session.commit()
        return experiment.id


@pytest.fixture
async def setup(sessions: Sessions) -> tuple[uuid.UUID, uuid.UUID, list[uuid.UUID]]:
    alice = await make_user(sessions, "alice")
    bob = await make_user(sessions, "bob")
    models = await make_models(sessions, "m-fast", "m-slow", "m-third")
    return alice, bob, models


# --- saving and reading back -----------------------------------------------------


async def test_save_and_read_back(sessions: Sessions, setup: tuple) -> None:  # type: ignore[type-arg]
    alice, _, models = setup
    # Deliberately not in creation order: selection order must be preserved.
    experiment_id = await save(sessions, alice, draft(models[2], models[0]))
    async with sessions() as session:
        loaded = await SqlExperimentRepository(session, alice).get(experiment_id)
    assert loaded is not None
    assert loaded.owner_id == alice
    assert loaded.name == "Compare tones"
    assert loaded.system_prompt == "Be concise."
    assert [m.model_id for m in loaded.models] == [models[2], models[0]]
    assert [m.settings for m in loaded.models] == [{"temperature": 0.0}, {"temperature": 0.2}]
    assert loaded.created_at == loaded.updated_at


async def test_unknown_model_is_rejected_and_nothing_is_saved(
    sessions: Sessions,
    setup: tuple,  # type: ignore[type-arg]
) -> None:
    alice, _, models = setup
    bogus = uuid.uuid4()
    async with sessions() as session:
        with pytest.raises(UnknownModelError, match=str(bogus)):
            await SqlExperimentRepository(session, alice).add(draft(models[0], bogus))
    async with sessions() as session:
        assert await SqlExperimentRepository(session, alice).list_recent() == []


async def test_list_recent_is_newest_first_with_children_loaded(
    sessions: Sessions,
    setup: tuple,  # type: ignore[type-arg]
) -> None:
    alice, _, models = setup
    first = await save(sessions, alice, draft(models[0], name="First"))
    second = await save(sessions, alice, draft(models[1], models[2], name="Second"))
    async with sessions() as session:
        listed = await SqlExperimentRepository(session, alice).list_recent()
    assert [e.id for e in listed] == [second, first]
    assert [len(e.models) for e in listed] == [2, 1]


async def test_rename_updates_name_and_timestamp(sessions: Sessions, setup: tuple) -> None:  # type: ignore[type-arg]
    alice, _, models = setup
    experiment_id = await save(sessions, alice, draft(models[0]))
    async with sessions() as session:
        renamed = await SqlExperimentRepository(session, alice).rename(experiment_id, "  New name ")
        await session.commit()
    assert renamed is not None
    assert renamed.name == "New name"
    assert renamed.updated_at > renamed.created_at
    assert len(renamed.models) == 1


async def test_delete_removes_experiment_and_its_configs(sessions: Sessions, setup: tuple) -> None:  # type: ignore[type-arg]
    alice, _, models = setup
    experiment_id = await save(sessions, alice, draft(models[0], models[1]))
    async with sessions() as session:
        assert await SqlExperimentRepository(session, alice).delete(experiment_id) is True
        await session.commit()
    async with sessions() as session:
        assert await SqlExperimentRepository(session, alice).get(experiment_id) is None
        assert list(await session.scalars(select(ExperimentModelConfigRow))) == []


async def test_list_limit_is_bounded(sessions: Sessions, setup: tuple) -> None:  # type: ignore[type-arg]
    alice, _, _ = setup
    async with sessions() as session:
        with pytest.raises(ValueError, match="limit"):
            await SqlExperimentRepository(session, alice).list_recent(limit=1000)


# --- isolation: Bob can never see or touch Alice's experiment ---------------------


async def test_other_users_experiment_is_indistinguishable_from_missing(
    sessions: Sessions,
    setup: tuple,  # type: ignore[type-arg]
) -> None:
    alice, bob, models = setup
    alices = await save(sessions, alice, draft(models[0]))
    async with sessions() as session:
        as_bob = SqlExperimentRepository(session, bob)
        # Same answers as for an ID that doesn't exist: the API can only say 404.
        assert await as_bob.get(alices) is None
        assert await as_bob.get(uuid.uuid4()) is None
        assert await as_bob.list_recent() == []
        assert await as_bob.rename(alices, "hijacked") is None
        assert await as_bob.delete(alices) is False
        await session.commit()
    async with sessions() as session:
        still_there = await SqlExperimentRepository(session, alice).get(alices)
    assert still_there is not None
    assert still_there.name == "Compare tones"


async def test_each_user_lists_only_their_own(sessions: Sessions, setup: tuple) -> None:  # type: ignore[type-arg]
    alice, bob, models = setup
    await save(sessions, alice, draft(models[0], name="Alice's"))
    await save(sessions, bob, draft(models[0], name="Bob's"))
    async with sessions() as session:
        alices = await SqlExperimentRepository(session, alice).list_recent()
        bobs = await SqlExperimentRepository(session, bob).list_recent()
    assert [e.name for e in alices] == ["Alice's"]
    assert [e.name for e in bobs] == ["Bob's"]


# --- scoping canary --------------------------------------------------------------


@contextmanager
def captured_sql(engine: AsyncEngine) -> Iterator[list[str]]:
    statements: list[str] = []

    def capture(conn: object, cursor: object, statement: str, *args: object) -> None:
        statements.append(" ".join(statement.split()))

    event.listen(engine.sync_engine, "before_cursor_execute", capture)
    try:
        yield statements
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", capture)


async def test_every_statement_on_experiments_is_scoped_by_owner(
    db_engine: AsyncEngine,
    sessions: Sessions,
    setup: tuple,  # type: ignore[type-arg]
) -> None:
    """A tripwire: if someone adds a query without the owner filter, this fails.

    It inspects the SQL actually sent to PostgreSQL by every repository method.
    """
    alice, _, models = setup
    experiment_id = await save(sessions, alice, draft(models[0]))
    with captured_sql(db_engine) as statements:
        async with sessions() as session:
            repo = SqlExperimentRepository(session, alice)
            await repo.get(experiment_id)
            await repo.list_recent()
            await repo.rename(experiment_id, "Renamed")
            await repo.delete(experiment_id)
            await session.rollback()
    touching = [
        sql
        for sql in statements
        if any(f"{verb} experiments" in sql for verb in ("FROM", "UPDATE", "INTO"))
    ]
    assert len(touching) >= 4
    for sql in touching:
        assert "experiments.user_id = " in sql, f"unscoped query: {sql}"
