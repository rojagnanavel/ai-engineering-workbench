"""Integration tests against a real PostgreSQL (the compose `workbench_test` database).

Locally, these tests are skipped with a clear reason if the database isn't running.
In CI, REQUIRE_DB=1 turns "unreachable" into a failure, so missing infrastructure
can't hide behind a green-but-skipped run.
"""

import asyncio
import os
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.infrastructure.persistence.database import ping

_REPO_ROOT = Path(__file__).resolve().parents[3]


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
