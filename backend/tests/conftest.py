from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app

# Unit tests must never touch a real database. Port 1 refuses connections
# immediately, so anything that does try to connect fails fast and visibly.
UNREACHABLE_DATABASE_URL = "postgresql+asyncpg://unit:unit@127.0.0.1:1/unit"


def make_settings(**overrides: object) -> Settings:
    """Settings isolated from the developer's .env file and from defaults drift."""
    values: dict[str, object] = {
        "app_env": "test",
        "database_url": UNREACHABLE_DATABASE_URL,
        **overrides,
    }
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    return create_app(settings)


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    # raise_server_exceptions=False: assert on the 500 response clients really get.
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client
