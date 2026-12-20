from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from fastapi.testclient import TestClient
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.infrastructure.persistence.base import Base
from app.main import create_app
from tests.conftest import make_settings

pytestmark = pytest.mark.integration

_ALEMBIC_INI = Path(__file__).resolve().parents[2] / "alembic.ini"


def _alembic_config(database_url: str) -> Config:
    config = Config(str(_ALEMBIC_INI))
    config.attributes["database_url"] = database_url
    config.attributes["skip_logging_config"] = True
    return config


@pytest.fixture
def migrated(test_database_url: str) -> Iterator[Config]:
    config = _alembic_config(test_database_url)
    command.downgrade(config, "base")  # start clean even if a previous run aborted
    command.upgrade(config, "head")
    yield config
    command.downgrade(config, "base")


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
    assert version == "0001"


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
