"""The error envelope contract (TDD §6): consistent shape, safe content, correlated."""

from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.core.errors import NotFoundError


class Payload(BaseModel):
    count: int


@pytest.fixture
def app(app: FastAPI) -> FastAPI:
    # Test-only routes that exercise each error path.
    @app.get("/_test/not-found")
    async def not_found() -> None:
        raise NotFoundError()

    @app.get("/_test/boom")
    async def boom() -> None:
        raise RuntimeError("database password is hunter2")

    @app.post("/_test/validate")
    async def validate(payload: Payload) -> Payload:
        return payload

    return app


def assert_envelope(response: Any, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status
    body = response.json()
    assert set(body) == {"error"}
    error: dict[str, Any] = body["error"]
    assert error["code"] == code
    assert isinstance(error["message"], str) and error["message"]
    # The body's request_id matches the header, so a user's error report can be traced.
    assert error["request_id"] == response.headers["X-Request-ID"]
    return error


def test_app_error_uses_envelope(client: TestClient) -> None:
    assert_envelope(client.get("/_test/not-found"), 404, "not_found")


def test_unknown_route_uses_envelope(client: TestClient) -> None:
    assert_envelope(client.get("/does-not-exist"), 404, "not_found")


def test_wrong_method_uses_envelope(client: TestClient) -> None:
    assert_envelope(client.delete("/health/live"), 405, "method_not_allowed")


def test_validation_error_names_field_without_echoing_input(client: TestClient) -> None:
    secret_looking = "sk-this-should-never-be-echoed"
    response = client.post("/_test/validate", json={"count": secret_looking})
    error = assert_envelope(response, 422, "validation_error")
    assert error["details"][0]["loc"] == ["body", "count"]
    assert secret_looking not in response.text


def test_unhandled_exception_is_generic_and_correlated(client: TestClient) -> None:
    response = client.get("/_test/boom")
    error = assert_envelope(response, 500, "internal_error")
    assert "hunter2" not in response.text
    assert error["details"] is None
