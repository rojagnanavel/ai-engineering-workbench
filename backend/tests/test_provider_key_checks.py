"""Key checks for OpenAI, Anthropic and Google (ADR-017), through the real SDKs.

Each SDK is pointed at a local fake server that answers the way its provider
does, so these tests exercise the SDK's own request and error handling
without calling any real provider. The fake records which header carried the
key, proving each SDK authenticated the way its provider expects.
"""

import asyncio
import socket
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any

import pytest
import uvicorn
from pydantic import SecretStr
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from app.domain.generation import CredentialValidation, ProviderErrorCode
from app.infrastructure.provider_adapters.anthropic_adapter import AnthropicAdapter
from app.infrastructure.provider_adapters.google_adapter import GoogleAdapter
from app.infrastructure.provider_adapters.openai_adapter import OpenAIAdapter

GOOD = "sk-good-0123456789abcdef"


def outcome_for(key: str) -> str:
    """Keys name the behaviour the fake should show."""
    for name in ("good", "bad", "forbidden", "ratelimited", "boom", "overloaded", "slow"):
        if f"-{name}-" in key:
            return name
    return "bad"


@dataclass
class Fake:
    base: str
    seen_headers: list[str] = field(default_factory=list)


def error_body(provider: str, key: str, status: int) -> dict[str, Any]:
    # Real providers sometimes echo (part of) the key in error text, as OpenAI's
    # 401 does. The adapter must never pass that text on.
    message = f"Incorrect API key provided: {key}"
    if provider == "google":
        reason = "API_KEY_INVALID" if status == 400 else "OTHER"
        return {
            "error": {
                "code": status,
                "message": message,
                "status": "INVALID_ARGUMENT" if status == 400 else "UNAVAILABLE",
                "details": [
                    {"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": reason}
                ],
            }
        }
    return {"error": {"type": "error", "message": message}}


def build_fake(fake: Fake) -> Starlette:
    statuses = {"bad": 401, "forbidden": 403, "ratelimited": 429, "boom": 500, "overloaded": 529}
    success = {
        "openai": {"object": "list", "data": []},
        "anthropic": {"data": [], "has_more": False, "first_id": None, "last_id": None},
        "google": {"models": []},
    }

    def handler(provider: str, header: Callable[[Request], str | None]) -> Callable[..., Any]:
        async def endpoint(request: Request) -> JSONResponse:
            key = header(request) or ""
            fake.seen_headers.append(f"{provider}:{key}")
            outcome = outcome_for(key)
            if outcome == "slow":
                await asyncio.sleep(1.5)  # longer than the 0.5 s limit used below
            if outcome in ("good", "slow"):
                return JSONResponse(success[provider])
            status = statuses[outcome]
            if provider == "google" and outcome == "bad":
                status = 400  # Gemini reports a bad key as 400 API_KEY_INVALID
            return JSONResponse(error_body(provider, key, status), status_code=status)

        return endpoint

    def bearer(request: Request) -> str | None:
        value = request.headers.get("authorization", "")
        return value.removeprefix("Bearer ") if value.startswith("Bearer ") else None

    return Starlette(
        routes=[
            Route("/openai/v1/models", handler("openai", bearer)),
            # anthropic SDK 2.x sends API keys as a bearer token (older: x-api-key).
            Route("/anthropic/v1/models", handler("anthropic", bearer)),
            Route(
                "/google/{version}/models",
                handler("google", lambda r: r.headers.get("x-goog-api-key")),
            ),
        ]
    )


@pytest.fixture
async def fake() -> AsyncIterator[Fake]:
    state = Fake(base="")
    server = uvicorn.Server(
        uvicorn.Config(build_fake(state), host="127.0.0.1", port=0, log_level="warning")
    )
    task = asyncio.create_task(server.serve())
    while not server.started:  # noqa: ASYNC110
        await asyncio.sleep(0.01)
    state.base = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    try:
        yield state
    finally:
        server.should_exit = True
        await task


Adapter = OpenAIAdapter | AnthropicAdapter | GoogleAdapter


def adapters(base: str, timeout: float = 2.0) -> dict[str, Adapter]:
    return {
        "openai": OpenAIAdapter(base_url=f"{base}/openai/v1", timeout_seconds=timeout),
        "anthropic": AnthropicAdapter(base_url=f"{base}/anthropic", timeout_seconds=timeout),
        "google": GoogleAdapter(base_url=f"{base}/google/", timeout_seconds=timeout),
    }


PROVIDERS = ["openai", "anthropic", "google"]


async def check(
    fake: Fake, provider: str, key: str, limit_seconds: float = 2.0
) -> CredentialValidation:
    adapter = adapters(fake.base, limit_seconds)[provider]
    return await adapter.validate_credential(SecretStr(key))


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_a_working_key_validates_and_is_sent_the_providers_way(
    fake: Fake, provider: str
) -> None:
    result = await check(fake, provider, GOOD)
    assert result == CredentialValidation(valid=True)
    assert fake.seen_headers == [f"{provider}:{GOOD}"]


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize(
    ("key", "code"),
    [
        ("sk-x-bad-123456789", ProviderErrorCode.INVALID_CREDENTIALS),
        ("sk-x-forbidden-1234567", ProviderErrorCode.INVALID_CREDENTIALS),
        ("sk-x-ratelimited-12345", ProviderErrorCode.RATE_LIMITED),
        ("sk-x-boom-1234567890", ProviderErrorCode.PROVIDER_UNAVAILABLE),
        ("sk-x-overloaded-12345", ProviderErrorCode.PROVIDER_UNAVAILABLE),
    ],
    ids=["bad key", "forbidden", "rate limited", "server error", "overloaded"],
)
async def test_failures_map_to_our_codes_without_the_providers_text(
    fake: Fake, provider: str, key: str, code: ProviderErrorCode
) -> None:
    result = await check(fake, provider, key)
    assert not result.valid and result.error is not None
    assert result.error.code is code
    assert result.error.provider == provider
    assert key not in result.error.message and "Incorrect API key" not in result.error.message
    assert fake.seen_headers == [f"{provider}:{key}"]  # one attempt: no SDK retries


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_a_slow_provider_times_out(fake: Fake, provider: str) -> None:
    result = await check(fake, provider, "sk-x-slow-1234567890", limit_seconds=0.5)
    assert result.error is not None and result.error.code is ProviderErrorCode.TIMEOUT


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_an_unreachable_provider_is_reported_as_unavailable(provider: str) -> None:
    with socket.socket() as sock:  # a port with nothing listening
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    result = await adapters(f"http://127.0.0.1:{port}")[provider].validate_credential(
        SecretStr(GOOD)
    )
    assert result.error is not None
    assert result.error.code is ProviderErrorCode.PROVIDER_UNAVAILABLE
