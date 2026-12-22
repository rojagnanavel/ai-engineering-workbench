"""Authentication boundary: missing, malformed, wrong and valid credentials (FR-01)."""

import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx2 import Response  # Starlette's TestClient uses httpx2
from pydantic import SecretStr

from app.api.deps import CurrentPrincipal
from app.core.auth import InvalidCredentialsError, Principal
from app.core.auth.dev import DevAuthVerifier
from app.core.config import AppEnv
from app.main import create_app
from tests.conftest import make_settings

DEV_TOKEN = "test-dev-token"


@pytest.fixture
def app() -> FastAPI:
    app = create_app(make_settings(dev_auth_token=DEV_TOKEN, dev_auth_subject="alice"))

    # A test-only protected route. Real routes arrive in Milestone 2 and use the same dependency.
    @app.get("/_test/whoami")
    async def whoami(principal: CurrentPrincipal) -> dict[str, str | None]:
        return {"subject": principal.subject, "email": principal.email}

    return app


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def assert_401(response: Response) -> None:
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    error = response.json()["error"]
    assert error["code"] == "unauthenticated"
    assert error["message"] == "Authentication required."
    assert error["request_id"] == response.headers["X-Request-ID"]


def test_valid_dev_token_yields_principal(client: TestClient) -> None:
    response = client.get("/_test/whoami", headers=bearer(DEV_TOKEN))
    assert response.status_code == 200
    assert response.json() == {"subject": "alice", "email": "alice@dev.local"}


def test_missing_header_is_401(client: TestClient) -> None:
    assert_401(client.get("/_test/whoami"))


@pytest.mark.parametrize(
    "header",
    [
        f"Basic {DEV_TOKEN}",  # wrong scheme
        "Bearer",  # scheme without token
        "Bearer ",  # empty token
        DEV_TOKEN,  # no scheme at all
    ],
)
def test_malformed_header_is_401(client: TestClient, header: str) -> None:
    assert_401(client.get("/_test/whoami", headers={"Authorization": header}))


def test_wrong_token_is_401_without_echoing_it(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    response = client.get("/_test/whoami", headers=bearer("sk-guessed-token-xyz"))
    assert_401(response)
    assert "sk-guessed-token-xyz" not in response.text
    assert "sk-guessed-token-xyz" not in caplog.text
    assert any(r.getMessage() == "auth_rejected" for r in caplog.records)


def test_unprotected_routes_stay_public(client: TestClient) -> None:
    # Health probes must work without credentials (load balancers don't log in).
    assert client.get("/health/live").status_code == 200


def test_verifier_is_replaceable(app: FastAPI) -> None:
    """Any object satisfying the AuthVerifier protocol works, which is how M4 swaps in Supabase."""

    class StubVerifier:
        async def verify(self, token: str) -> Principal:
            if token != "stub":
                raise InvalidCredentialsError("unknown stub token")
            return Principal(subject="bob")

    app.state.auth_verifier = StubVerifier()
    with TestClient(app) as client:
        assert client.get("/_test/whoami", headers=bearer("stub")).json()["subject"] == "bob"
        assert client.get("/_test/whoami", headers=bearer(DEV_TOKEN)).status_code == 401


def test_dev_verifier_refuses_production_even_if_settings_guard_is_bypassed() -> None:
    with pytest.raises(RuntimeError, match="never be used in production"):
        DevAuthVerifier(token=SecretStr("x"), subject="s", app_env=AppEnv.PRODUCTION)


def test_supabase_mode_without_a_project_url_refuses_to_start() -> None:
    # Better to refuse to start than to start with no real verification.
    with pytest.raises(ValueError, match="requires SUPABASE_URL"):
        create_app(make_settings(auth_mode="supabase"))


def test_dev_token_never_appears_in_settings_repr() -> None:
    settings = make_settings(dev_auth_token="super-secret-dev")
    assert "super-secret-dev" not in repr(settings)
