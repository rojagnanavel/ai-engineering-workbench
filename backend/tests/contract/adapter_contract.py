"""The shared provider-adapter contract (TDD §2, ADR-002).

Every adapter's tests subclass AdapterContract and provide the fixtures below.
The mock runs it in-process; the OpenAI, Anthropic and Google adapters (M5) will
run it against recorded or stubbed SDK responses. A new adapter is "done" only
when this whole class passes for it.
"""

import pytest
from pydantic import SecretStr

from app.domain.generation import (
    CancellationOutcome,
    GenerationRequest,
    ProviderAdapter,
    ProviderError,
    ProviderErrorCode,
    StreamCompleted,
    StreamEvent,
    TextDelta,
)

SECRET = "sk-contract-test-0123456789"


async def collect(
    adapter: ProviderAdapter, request: GenerationRequest, credential: SecretStr
) -> list[StreamEvent]:
    return [event async for event in adapter.stream(request, credential)]


class AdapterContract:
    """Fixtures each subclass must provide:

    adapter              -> the adapter under test
    credential           -> a credential the adapter accepts
    ok_request           -> a request that succeeds
    unknown_model_request-> a request for a model the provider doesn't have
    failing_request      -> a request that fails after some output (mid-stream)
    """

    async def test_stream_is_deltas_then_exactly_one_completion(
        self, adapter: ProviderAdapter, ok_request: GenerationRequest, credential: SecretStr
    ) -> None:
        events = await collect(adapter, ok_request, credential)
        assert events, "a successful stream emits events"
        assert isinstance(events[-1], StreamCompleted)
        assert all(isinstance(e, TextDelta) for e in events[:-1])
        assert sum(isinstance(e, StreamCompleted) for e in events) == 1
        assert any(isinstance(e, TextDelta) and e.text for e in events)

    async def test_generate_equals_concatenated_stream(
        self, adapter: ProviderAdapter, ok_request: GenerationRequest, credential: SecretStr
    ) -> None:
        events = await collect(adapter, ok_request, credential)
        streamed = "".join(e.text for e in events if isinstance(e, TextDelta))
        result = await adapter.generate(ok_request, credential)
        assert result.text == streamed
        final = events[-1]
        assert isinstance(final, StreamCompleted)
        assert result.finish_reason == final.finish_reason
        assert result.usage == final.usage

    async def test_usage_is_non_negative_or_unknown(
        self, adapter: ProviderAdapter, ok_request: GenerationRequest, credential: SecretStr
    ) -> None:
        result = await adapter.generate(ok_request, credential)
        if result.usage is not None:
            for value in (result.usage.input_tokens, result.usage.output_tokens):
                assert value is None or value >= 0

    async def test_unknown_model_is_a_normalised_error(
        self,
        adapter: ProviderAdapter,
        unknown_model_request: GenerationRequest,
        credential: SecretStr,
    ) -> None:
        with pytest.raises(ProviderError) as caught:
            await collect(adapter, unknown_model_request, credential)
        assert caught.value.code is ProviderErrorCode.MODEL_UNAVAILABLE
        assert caught.value.retryable is False

    async def test_mid_stream_failure_raises_only_provider_error(
        self, adapter: ProviderAdapter, failing_request: GenerationRequest, credential: SecretStr
    ) -> None:
        received: list[StreamEvent] = []
        with pytest.raises(ProviderError) as caught:
            async for event in adapter.stream(failing_request, credential):
                received.append(event)
        assert received, "partial output arrives before the failure"
        assert not any(isinstance(e, StreamCompleted) for e in received)
        assert caught.value.message  # safe, non-empty user-facing text

    async def test_invalid_credential_is_rejected(
        self, adapter: ProviderAdapter, invalid_credential: SecretStr
    ) -> None:
        outcome = await adapter.validate_credential(invalid_credential)
        assert outcome.valid is False
        assert outcome.error is not None
        assert outcome.error.code is ProviderErrorCode.INVALID_CREDENTIALS

    async def test_valid_credential_is_accepted(
        self, adapter: ProviderAdapter, credential: SecretStr
    ) -> None:
        assert (await adapter.validate_credential(credential)).valid is True

    async def test_early_close_does_not_raise(
        self, adapter: ProviderAdapter, ok_request: GenerationRequest, credential: SecretStr
    ) -> None:
        # How cancellation stops a run: the consumer stops reading and closes.
        stream = adapter.stream(ok_request, credential)
        first = await anext(stream)
        assert isinstance(first, TextDelta)
        await stream.aclose()

    async def test_cancel_reports_an_honest_outcome(self, adapter: ProviderAdapter) -> None:
        assert await adapter.cancel("no-such-request") in set(CancellationOutcome)

    async def test_errors_never_contain_the_credential(
        self, adapter: ProviderAdapter, failing_request: GenerationRequest
    ) -> None:
        credential = SecretStr(SECRET)
        with pytest.raises(ProviderError) as caught:
            await collect(adapter, failing_request, credential)
        error = caught.value
        for text in (str(error), repr(error), str(error.to_dict()), error.message):
            assert SECRET not in text
