from collections.abc import Iterator

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.infrastructure.persistence.base import Base
from app.main import create_app
from tests.conftest import make_settings
from tests.integration.conftest import alembic_config

pytestmark = pytest.mark.integration


@pytest.fixture
def migrated(schema_at_head: str) -> Iterator[Config]:
    config = alembic_config(schema_at_head)
    yield config
    command.upgrade(config, "head")  # leave the schema at head for the tests that follow


def test_ready_returns_ok_with_real_database(test_database_url: str) -> None:
    app = create_app(make_settings(database_url=test_database_url))
    with TestClient(app) as client:
        response = client.get("/health/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "checks": {"database": "ok"}}


def test_migrations_round_trip(migrated: Config) -> None:
    # upgrade head -> downgrade base -> upgrade head must all succeed. A migration
    # that can't be reversed is found now, not during an incident rollback.
    command.downgrade(migrated, "base")
    command.upgrade(migrated, "head")


async def test_head_revision_is_recorded(migrated: Config, engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        version = (
            await connection.execute(text("SELECT version_num FROM alembic_version"))
        ).scalar_one()
    # Compared to the script directory's head, so this doesn't need editing per migration.
    assert version == ScriptDirectory.from_config(migrated).get_current_head()


async def test_migrations_match_orm_models(migrated: Config, engine: AsyncEngine) -> None:
    # Guards against "changed a model, forgot the migration": after upgrading to
    # head, autogenerate must find no difference between the DB and the ORM metadata.
    def diff(connection: Connection) -> list[object]:
        context = MigrationContext.configure(connection, opts={"compare_type": True})
        return list(compare_metadata(context, Base.metadata))

    async with engine.connect() as connection:
        differences = await connection.run_sync(diff)
    assert differences == []


async def test_idle_worker_source_polls_real_database(engine: AsyncEngine) -> None:
    from app.infrastructure.workers.loop import IdleWorkSource

    assert await IdleWorkSource(engine).poll() == 0
