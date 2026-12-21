"""Step 2.2: catalogue seed against PostgreSQL, and GET /api/v1/models."""

import asyncio

import pytest
import yaml
from fastapi.testclient import TestClient
from httpx2 import Response  # Starlette's TestClient uses httpx2
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.infrastructure.catalogue.file import (
    CatalogueError,
    CatalogueFile,
    load_catalogue,
    parse_catalogue,
)
from app.infrastructure.catalogue.seed import SeedReport, sync_catalogue
from app.infrastructure.persistence.tables import ModelRow
from app.main import create_app
from tests.conftest import make_settings
from tests.test_catalogue_file import REPO_CATALOGUE, entry

pytestmark = pytest.mark.integration

Sessions = async_sessionmaker[AsyncSession]
TOKEN = "catalogue-test-token"


def catalogue(*models: dict[str, object]) -> CatalogueFile:
    return parse_catalogue(yaml.safe_dump({"version": 1, "models": list(models)}))


async def seed(sessions: Sessions, file: CatalogueFile, settings: Settings) -> SeedReport:
    async with sessions() as session, session.begin():
        return await sync_catalogue(session, file, settings)


@pytest.fixture
def mock_on() -> Settings:
    return make_settings(mock_provider_enabled=True)


# --- seed ----------------------------------------------------------------------


async def test_seed_inserts_then_is_idempotent(sessions: Sessions, mock_on: Settings) -> None:
    file = catalogue(entry(), entry(provider_model_id="m2"))
    first = await seed(sessions, file, mock_on)
    second = await seed(sessions, file, mock_on)
    assert first.inserted == ["mock/m1", "mock/m2"]
    assert second.inserted == second.updated == []
    assert second.unchanged == ["mock/m1", "mock/m2"]


async def test_seed_updates_only_changed_models(sessions: Sessions, mock_on: Settings) -> None:
    await seed(sessions, catalogue(entry(), entry(provider_model_id="m2")), mock_on)
    report = await seed(
        sessions, catalogue(entry(display_name="Renamed"), entry(provider_model_id="m2")), mock_on
    )
    assert report.updated == ["mock/m1"]
    assert report.unchanged == ["mock/m2"]
    async with sessions() as session:
        names = set(await session.scalars(select(ModelRow.display_name)))
    assert names == {"Renamed", "M1"}


async def test_seed_keeps_model_id_stable_across_updates(
    sessions: Sessions, mock_on: Settings
) -> None:
    await seed(sessions, catalogue(entry()), mock_on)
    async with sessions() as session:
        before = await session.scalar(select(ModelRow.id))
    await seed(sessions, catalogue(entry(status="deprecated")), mock_on)
    async with sessions() as session:
        after = await session.scalar(select(ModelRow.id))
    assert before == after  # runs reference this ID forever


async def test_seed_refuses_to_drop_a_model(sessions: Sessions, mock_on: Settings) -> None:
    await seed(sessions, catalogue(entry(), entry(provider_model_id="m2")), mock_on)
    with pytest.raises(CatalogueError, match=r"mock/m2.*status: retired"):
        await seed(sessions, catalogue(entry()), mock_on)


async def test_seed_skips_mock_models_when_disabled(sessions: Sessions) -> None:
    report = await seed(sessions, catalogue(entry()), make_settings(mock_provider_enabled=False))
    assert report.skipped == ["mock/m1"]
    async with sessions() as session:
        assert await session.scalar(text("SELECT count(*) FROM models")) == 0


async def test_seed_skips_entries_for_other_environments(
    sessions: Sessions, mock_on: Settings
) -> None:
    report = await seed(sessions, catalogue(entry(environments=["development"])), mock_on)
    assert report.skipped == ["mock/m1"]  # mock_on is APP_ENV=test


async def test_concurrent_seeds_do_not_conflict(sessions: Sessions, mock_on: Settings) -> None:
    file = catalogue(entry(), entry(provider_model_id="m2"))
    reports = await asyncio.gather(*(seed(sessions, file, mock_on) for _ in range(4)))
    # The advisory lock serialises them: exactly one inserts, the rest see no work.
    assert sum(len(r.inserted) for r in reports) == 2
    assert sum(len(r.unchanged) for r in reports) == 6


async def test_committed_catalogue_seeds(sessions: Sessions, mock_on: Settings) -> None:
    report = await seed(sessions, load_catalogue(REPO_CATALOGUE), mock_on)
    assert report.inserted and not report.skipped


# --- GET /api/v1/models ------------------------------------------------------------


async def seed_fixture_models(sessions: Sessions, settings: Settings) -> None:
    await seed(
        sessions,
        catalogue(
            entry(provider_model_id="b-active", display_name="B Active"),
            entry(
                provider_model_id="a-deprecated", display_name="A Deprecated", status="deprecated"
            ),
            entry(provider_model_id="retired", display_name="Gone", status="retired"),
        ),
        settings,
    )


def get_models(database_url: str, *, mock_enabled: bool, token: str | None = TOKEN) -> Response:
    app = create_app(
        make_settings(
            database_url=database_url, dev_auth_token=TOKEN, mock_provider_enabled=mock_enabled
        )
    )
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    with TestClient(app) as client:
        response: Response = client.get("/api/v1/models", headers=headers)
    return response


async def test_lists_selectable_models_sorted(
    sessions: Sessions, mock_on: Settings, schema_at_head: str
) -> None:
    await seed_fixture_models(sessions, mock_on)
    response = get_models(schema_at_head, mock_enabled=True)
    assert response.status_code == 200
    items = response.json()["items"]
    assert [m["display_name"] for m in items] == ["A Deprecated", "B Active"]  # retired hidden
    first = items[0]
    assert first["status"] == "deprecated"
    assert first["capabilities"]["parameters"]["max_output_tokens"] == {
        "min": 1,
        "max": 100,
        "default": None,
    }
    assert set(first) == {
        "id",
        "provider",
        "provider_model_id",
        "display_name",
        "description",
        "status",
        "context_window",
        "max_output_tokens",
        "capabilities",
    }


async def test_mock_models_hidden_when_mock_disabled(
    sessions: Sessions, mock_on: Settings, schema_at_head: str
) -> None:
    await seed_fixture_models(sessions, mock_on)  # rows exist in the database...
    response = get_models(schema_at_head, mock_enabled=False)
    assert response.json() == {"items": []}  # ...but are never served


def test_models_requires_authentication(schema_at_head: str) -> None:
    response = get_models(schema_at_head, mock_enabled=True, token=None)
    assert response.status_code == 401


async def test_corrupted_capabilities_are_not_served(
    sessions: Sessions, mock_on: Settings, schema_at_head: str
) -> None:
    await seed(sessions, catalogue(entry()), mock_on)
    async with sessions() as session, session.begin():
        await session.execute(text("""UPDATE models SET capabilities = '{"streaming": "maybe"}'"""))
    app = create_app(
        make_settings(database_url=schema_at_head, dev_auth_token=TOKEN, mock_provider_enabled=True)
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/api/v1/models", headers={"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"
