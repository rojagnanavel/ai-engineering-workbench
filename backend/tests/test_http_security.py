"""Step 4.8: response headers and the request size limit, on every kind of response."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from starlette.types import Message, Receive, Scope, Send

from app.core.config import AppEnv
from app.core.http_security import API_CSP, RequestBodyLimitMiddleware
from app.main import create_app
from tests.conftest import make_settings

AUTH = {"Authorization": "Bearer dev-local-token"}


def assert_protected(headers: object) -> None:
    get = headers.get  # type: ignore[attr-defined]
    assert get("X-Content-Type-Options") == "nosniff"
    assert get("X-Frame-Options") == "DENY"
    assert get("Referrer-Policy") == "no-referrer"
    assert get("Content-Security-Policy") == API_CSP
    assert get("Cache-Control") == "no-store"


@pytest.mark.parametrize(
    ("path", "status"),
    [
        ("/health/live", 200),
        ("/api/v1/experiments", 401),
        ("/nope", 404),
        ("/health/ready", 503),
    ],
)
def test_success_and_error_responses_are_protected(
    client: TestClient, path: str, status: int
) -> None:
    response = client.get(path)
    assert response.status_code == status
    assert_protected(response.headers)


def test_an_unhandled_500_is_protected_too(client: TestClient) -> None:
    # The unit-test database is unreachable, so an authenticated read crashes.
    response = client.get("/api/v1/experiments", headers=AUTH)
    assert response.status_code == 500
    assert_protected(response.headers)
    assert response.headers["X-Request-ID"]


def test_only_the_development_docs_page_has_no_csp(client: TestClient) -> None:
    assert "Content-Security-Policy" not in client.get("/docs").headers
    assert client.get("/openapi.json").headers["Content-Security-Policy"] == API_CSP


def test_https_is_enforced_only_in_production(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "Strict-Transport-Security" not in client.get("/health/live").headers
    monkeypatch.setattr("app.main.build_auth_verifier", lambda _settings: object())
    settings = make_settings(
        auth_mode="supabase", supabase_url="https://example.supabase.co"
    ).model_copy(update={"app_env": AppEnv.PRODUCTION})
    with TestClient(create_app(settings)) as production:
        header = production.get("/health/live").headers["Strict-Transport-Security"]
    assert header == "max-age=31536000"


# --- request size -----------------------------------------------------------------------


@pytest.fixture
def small() -> Iterator[TestClient]:
    app = create_app(
        make_settings(max_request_body_bytes=1024, cors_allowed_origins="http://web.test")
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


def chunks(total: int) -> Iterator[bytes]:
    for _ in range(total // 100):
        yield b" " * 100


@pytest.mark.parametrize("chunked", [False, True])
def test_an_oversized_body_is_refused(small: TestClient, chunked: bool) -> None:
    # Chunked uploads have no Content-Length, so the size is only known as it arrives.
    response = small.post(
        "/api/v1/experiments",
        content=chunks(2000) if chunked else b" " * 2000,
        headers={**AUTH, "Content-Type": "application/json", "Origin": "http://web.test"},
    )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "payload_too_large"
    assert response.headers["X-Request-ID"]
    # Without this the browser would hide the error from the frontend.
    assert response.headers["Access-Control-Allow-Origin"] == "http://web.test"


def test_a_body_at_the_limit_is_read(small: TestClient) -> None:
    response = small.post(
        "/api/v1/experiments",
        content=b" " * 1024,
        headers={**AUTH, "Content-Type": "application/json"},
    )
    assert response.status_code != 413


def test_the_default_limit_fits_both_prompts_at_their_maximum() -> None:
    settings = make_settings()
    worst_case_bytes_per_char = 6  # JSON "\\uXXXX"
    prompts = 2 * settings.max_prompt_chars * worst_case_bytes_per_char
    assert settings.max_request_body_bytes > prompts + 10_000


async def test_a_declared_oversize_is_refused_without_reading_any_of_it() -> None:
    async def never_called(scope: Scope, receive: Receive, send: Send) -> None:
        raise AssertionError("the request reached the app")

    async def receive() -> Message:
        raise AssertionError("the body was read")

    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)

    scope: Scope = {
        "type": "http",
        "method": "POST",
        "path": "/",
        "headers": [(b"content-length", b"2000")],
    }
    await RequestBodyLimitMiddleware(never_called, max_bytes=1024)(scope, receive, send)
    assert sent[0]["status"] == 413
