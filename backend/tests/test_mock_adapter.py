"""The mock adapter: the shared contract, plus its own deterministic behaviour."""

import pytest
from pydantic import SecretStr

from app.domain.generation import (
    CancellationOutcome,
    GenerationRequest,
    GenerationSettings,
    ProviderError,
    ProviderErrorCode,
    StreamCompleted,
    TextDelta,
)
from app.domain.providers import Provider
from app.infrastructure.catalogue.file import load_catalogue
from app.infrastructure.provider_adapters.mock import (
    DEFAULT_SCRIPTS,
    INVALID_CREDENTIAL,
    MockAdapter,
)
from app.infrastructure.provider_adapters.registry import (
    AdapterNotConfiguredError,
    build_adapter_registry,
)
from tests.conftest import make_settings
from tests.contract.adapter_contract import AdapterContract, collect
from tests.test_catalogue_file import REPO_CATALOGUE

delays: list[float] = []


async def no_sleep(seconds: float) -> None:
    delays.append(seconds)


def request(
    model: str = "mock-fast", prompt: str = "Explain idempotency keys", **settings: object
) -> GenerationRequest:
    return GenerationRequest(
        provider_model_id=model,
        prompt=prompt,
        settings=GenerationSettings(**settings),  # type: ignore[arg-type]
        request_id="run-1",
        system_prompt="Be brief.",
    )


@pytest.fixture
def adapter() -> MockAdapter:
    return MockAdapter(sleep=no_sleep)


@pytest.fixture
def credential() -> SecretStr:
    return SecretStr("mock-key")


@pytest.fixture
def invalid_credential() -> SecretStr:
    return SecretStr(INVALID_CREDENTIAL)


@pytest.fixture
def ok_request() -> GenerationRequest:
    return request()


@pytest.fixture
def unknown_model_request() -> GenerationRequest:
    return request(model="mock-does-not-exist")


@pytest.fixture
def failing_request() -> GenerationRequest:
    return request(model="mock-failing")


class TestMockAdapterContract(AdapterContract):
    """Runs every shared contract test against the mock."""


# --- mock-specific behaviour -----------------------------------------------------


async def test_output_is_deterministic(adapter: MockAdapter, credential: SecretStr) -> None:
    first = await adapter.generate(request(), credential)
    second = await adapter.generate(request(), credential)
    other_prompt = await adapter.generate(request(prompt="Something else"), credential)
    assert first == second
    assert first.text != other_prompt.text


async def test_usage_counts_words(adapter: MockAdapter, credential: SecretStr) -> None:
    result = await adapter.generate(request(prompt="one two three"), credential)
    assert result.usage is not None
    assert result.usage.input_tokens == 5  # "Be brief." + "one two three"
    assert result.usage.output_tokens == DEFAULT_SCRIPTS["mock-fast"].output_words


async def test_max_output_tokens_truncates_with_length_finish(
    adapter: MockAdapter, credential: SecretStr
) -> None:
    result = await adapter.generate(request(max_output_tokens=5), credential)
    assert result.finish_reason == "length"
    assert len(result.text.split()) == 5
    assert result.usage is not None and result.usage.output_tokens == 5


async def test_failing_model_fails_after_partial_output(
    adapter: MockAdapter, credential: SecretStr
) -> None:
    deltas: list[str] = []
    with pytest.raises(ProviderError) as caught:
        async for event in adapter.stream(request(model="mock-failing"), credential):
            assert isinstance(event, TextDelta)
            deltas.append(event.text)
    assert len(deltas) == DEFAULT_SCRIPTS["mock-failing"].fail_after_chunks
    assert caught.value.code is ProviderErrorCode.PROVIDER_UNAVAILABLE
    assert caught.value.retryable is True
    assert caught.value.provider_request_id == "mock-run-1"


async def test_non_streaming_model_emits_one_delta(
    adapter: MockAdapter, credential: SecretStr
) -> None:
    events = await collect(adapter, request(model="mock-legacy"), credential)
    assert [type(e) for e in events] == [TextDelta, StreamCompleted]


async def test_slow_model_waits_longer_between_chunks(credential: SecretStr) -> None:
    delays.clear()
    await MockAdapter(sleep=no_sleep).generate(request(model="mock-slow"), credential)
    slow_delays = list(delays)
    delays.clear()
    await MockAdapter(sleep=no_sleep).generate(request(model="mock-fast"), credential)
    assert max(slow_delays) > max(delays)


async def test_early_close_releases_the_stream(adapter: MockAdapter, credential: SecretStr) -> None:
    stream = adapter.stream(request(), credential)
    await anext(stream)
    assert adapter.open_streams == 1
    await stream.aclose()
    assert adapter.open_streams == 0


async def test_streams_close_after_success_and_failure(
    adapter: MockAdapter, credential: SecretStr
) -> None:
    await adapter.generate(request(), credential)
    with pytest.raises(ProviderError):
        await adapter.generate(request(model="mock-failing"), credential)
    assert adapter.open_streams == 0


async def test_cancel_confirms_known_mock_requests(adapter: MockAdapter) -> None:
    assert await adapter.cancel("mock-run-1") is CancellationOutcome.CONFIRMED
    assert await adapter.cancel("elsewhere-1") is CancellationOutcome.UNKNOWN


def test_every_catalogue_mock_model_has_a_script() -> None:
    catalogue_mocks = {
        m.provider_model_id
        for m in load_catalogue(REPO_CATALOGUE).models
        if m.provider is Provider.MOCK
    }
    assert catalogue_mocks == set(DEFAULT_SCRIPTS)


def test_catalogue_streaming_flag_matches_script() -> None:
    for model in load_catalogue(REPO_CATALOGUE).models:
        if model.provider is Provider.MOCK:
            assert (
                model.capabilities.streaming == DEFAULT_SCRIPTS[model.provider_model_id].streaming
            )


# --- registry --------------------------------------------------------------------


def test_registry_has_mock_only_when_enabled() -> None:
    assert build_adapter_registry(make_settings(mock_provider_enabled=True)).providers == {
        Provider.MOCK
    }
    registry = build_adapter_registry(make_settings(mock_provider_enabled=False))
    assert registry.providers == frozenset()
    with pytest.raises(AdapterNotConfiguredError, match="mock"):
        registry.get(Provider.MOCK)
