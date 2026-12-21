"""Integration tests against a real PostgreSQL (the compose `workbench_test` database).

Locally, these tests are skipped with a clear reason if the database isn't running.
In CI, REQUIRE_DB=1 turns "unreachable" into a failure, so missing infrastructure
can't hide behind a green-but-skipped run.
"""

import asyncio
import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

import app.infrastructure.persistence.tables  # noqa: F401  (registers tables)
from app.infrastructure.persistence.base import Base
from app.infrastructure.persistence.database import ping

_REPO_ROOT = Path(__file__).resolve().parents[3]
_ALEMBIC_INI = Path(__file__).resolve().parents[2] / "alembic.ini"


def alembic_config(database_url: str) -> Config:
    config = Config(str(_ALEMBIC_INI))
    config.attributes["database_url"] = database_url
    config.attributes["skip_logging_config"] = True
    return config


class _IntegrationSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=_REPO_ROOT / ".env", extra="ignore")
    test_database_url: str = ""


def _unavailable(message: str) -> None:
    if os.environ.get("REQUIRE_DB") == "1":
        pytest.fail(message)
    pytest.skip(message)


def _test_database_url() -> str:
    url = _IntegrationSettings().test_database_url
    if not url:
        _unavailable("TEST_DATABASE_URL not set (cp .env.example .env)")
    if not url.rstrip("/").endswith("_test"):
        # Integration tests drop and recreate schema. Refuse to aim them at a non-test DB.
        pytest.fail("TEST_DATABASE_URL must point at a database whose name ends in _test")
    return url


@pytest.fixture(scope="session")
def test_database_url() -> str:
    url = _test_database_url()

    async def reachable() -> bool:
        engine = create_async_engine(url, connect_args={"timeout": 2})
        try:
            await ping(engine, timeout_seconds=3)
            return True
        except Exception:
            return False
        finally:
            await engine.dispose()

    if not asyncio.run(reachable()):
        _unavailable("PostgreSQL test database unreachable (run: docker compose up -d)")
    return url


@pytest.fixture
async def engine(test_database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(test_database_url)
    yield engine
    await engine.dispose()


@pytest.fixture(scope="session")
def schema_at_head(test_database_url: str) -> str:
    """Rebuild the schema once per test session (from base, so stale state can't leak in)."""
    config = alembic_config(test_database_url)
    command.downgrade(config, "base")
    command.upgrade(config, "head")
    return test_database_url


@pytest.fixture
async def db_engine(schema_at_head: str) -> AsyncIterator[AsyncEngine]:
    """Engine on a migrated database; every table is emptied after each test.

    TRUNCATE (not drop/recreate) keeps tests fast. Every test starts from empty
    tables, so tests never depend on each other's data or order.
    """
    engine = create_async_engine(schema_at_head)
    yield engine
    tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
    async with engine.begin() as connection:
        await connection.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    await engine.dispose()


@pytest.fixture
def sessions(db_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(db_engine, expire_on_commit=False)


@pytest.fixture
async def models(sessions: async_sessionmaker[AsyncSession]) -> dict[str, uuid.UUID]:
    """Seed the committed catalogue; return provider_model_id -> id."""
    from app.infrastructure.catalogue.file import load_catalogue
    from app.infrastructure.catalogue.seed import sync_catalogue
    from app.infrastructure.persistence.tables import ModelRow
    from tests.conftest import make_settings
    from tests.test_catalogue_file import REPO_CATALOGUE

    async with sessions() as session, session.begin():
        await sync_catalogue(
            session, load_catalogue(REPO_CATALOGUE), make_settings(mock_provider_enabled=True)
        )
    async with sessions() as session:
        rows = await session.execute(select(ModelRow.provider_model_id, ModelRow.id))
        return {name: model_id for name, model_id in rows.all()}
