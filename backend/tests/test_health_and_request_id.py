import pytest
from fastapi.testclient import TestClient

from app.core.config import AppEnv
from app.main import create_app
from tests.conftest import make_settings


def test_live_returns_ok(client: TestClient) -> None:
    response = client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_every_response_gets_a_generated_request_id(client: TestClient) -> None:
    first = client.get("/health/live").headers["X-Request-ID"]
    second = client.get("/health/live").headers["X-Request-ID"]
    assert first and second and first != second


def test_safe_incoming_request_id_is_propagated(client: TestClient) -> None:
    response = client.get("/health/live", headers={"X-Request-ID": "trace-abc_123.x"})
    assert response.headers["X-Request-ID"] == "trace-abc_123.x"


def test_unsafe_incoming_request_id_is_replaced(client: TestClient) -> None:
    # Prevents log injection via a forged correlation ID.
    hostile = 'abc\n{"level":"ERROR"}'
    response = client.get("/health/live", headers={"X-Request-ID": hostile})
    assert response.headers["X-Request-ID"] != hostile
    assert len(response.headers["X-Request-ID"]) == 32  # uuid4 hex


def test_docs_are_disabled_in_production(monkeypatch: pytest.MonkeyPatch) -> None:
    # Production settings can't validate yet: they need real auth (step 4.5) and a
    # managed KMS (deferred, ADR-006/008). model_copy skips validation, so this
    # tests only that the app hides its docs when it believes it is in production.
    monkeypatch.setattr("app.main.build_auth_verifier", lambda _settings: object())
    prod_settings = make_settings(
        auth_mode="supabase", supabase_url="https://example.supabase.co"
    ).model_copy(update={"app_env": AppEnv.PRODUCTION})
    assert prod_settings.is_production
    prod = create_app(prod_settings)
    with TestClient(prod) as client:
        assert client.get("/docs").status_code == 404
        assert client.get("/openapi.json").status_code == 404


def test_docs_are_available_outside_production(client: TestClient) -> None:
    assert client.get("/openapi.json").status_code == 200


def test_ready_reports_unavailable_database_without_leaking_details(client: TestClient) -> None:
    # The unit-test DATABASE_URL points at a closed port (see conftest).
    response = client.get("/health/ready")
    assert response.status_code == 503
    assert response.json() == {"status": "not_ready", "checks": {"database": "unavailable"}}
    assert "127.0.0.1" not in response.text


def test_live_stays_ok_when_database_is_down(client: TestClient) -> None:
    # Liveness must not depend on the database, or an outage would cause restart loops.
    assert client.get("/health/live").status_code == 200
