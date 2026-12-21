"""Deterministic mock provider (TDD §2, ADR-012).

Same request in, same events out: no randomness, no network, no cost. Delays are
real by default, so development shows progressive streaming, but tests inject a
no-op sleep and run instantly.

Behaviour is scripted per provider_model_id, matching catalogue/models.yaml.
"""

import asyncio
import hashlib
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import aclosing
from dataclasses import dataclass, field

from pydantic import SecretStr

from app.domain.generation import (
    CancellationOutcome,
    CredentialValidation,
    GenerationRequest,
    GenerationResult,
    ProviderError,
    ProviderErrorCode,
    StreamCompleted,
    StreamEvent,
    TextDelta,
    UsageMetadata,
)

Sleep = Callable[[float], Awaitable[None]]

PROVIDER = "mock"
INVALID_CREDENTIAL = "mock-invalid"  # the one credential the mock rejects

_CORPUS = (
    "databases keep promises by writing them down before saying yes and readers "
    "trust the order because every change waits its turn while models compare "
    "answers side by side so differences become visible"
).split()


@dataclass(frozen=True, slots=True)
class MockScript:
    output_words: int = 40
    words_per_chunk: int = 2
    first_chunk_delay_seconds: float = 0.05
    chunk_delay_seconds: float = 0.03
    streaming: bool = True
    # Raise this error after emitting this many chunks (partial output, then failure).
    fail_after_chunks: int | None = None
    failure: ProviderErrorCode = ProviderErrorCode.PROVIDER_UNAVAILABLE
    # Go silent after this many chunks (a provider that hangs mid-stream).
    stall_after_chunks: int | None = None
    stall_seconds: float = 3600.0


DEFAULT_SCRIPTS: dict[str, MockScript] = {
    "mock-fast": MockScript(output_words=40, chunk_delay_seconds=0.03),
    "mock-slow": MockScript(
        output_words=60, first_chunk_delay_seconds=0.6, chunk_delay_seconds=0.25
    ),
    "mock-failing": MockScript(output_words=40, chunk_delay_seconds=0.1, fail_after_chunks=4),
    "mock-legacy": MockScript(output_words=25, streaming=False, first_chunk_delay_seconds=1.0),
    # Starts streaming, then goes silent for an hour: exercises the run time limit.
    "mock-timeout": MockScript(output_words=40, chunk_delay_seconds=0.1, stall_after_chunks=3),
}


def mock_output(request: GenerationRequest, words: int) -> list[str]:
    """Deterministic text: depends only on the model, prompt and length."""
    digest = hashlib.sha256(f"{request.provider_model_id}\n{request.prompt}".encode()).digest()
    start = digest[0] % len(_CORPUS)
    excerpt = " ".join(request.prompt.split()[:6])
    head = f"[{request.provider_model_id}] On '{excerpt}':".split()
    body = [_CORPUS[(start + i) % len(_CORPUS)] for i in range(max(words - len(head), 0))]
    return (head + body)[:words]


def _count_words(*texts: str | None) -> int:
    return sum(len(text.split()) for text in texts if text)


@dataclass
class MockAdapter:
    scripts: dict[str, MockScript] = field(default_factory=lambda: dict(DEFAULT_SCRIPTS))
    sleep: Sleep = asyncio.sleep
    # For tests: how many streams are currently open (proves early close cleans up).
    open_streams: int = 0

    async def stream(
        self, request: GenerationRequest, credential: SecretStr
    ) -> AsyncGenerator[StreamEvent]:
        script = self._script(request)
        self._check_credential(credential, request.provider_model_id)

        words = mock_output(request, script.output_words)
        finish_reason = "stop"
        limit = request.settings.max_output_tokens
        if limit is not None and limit < len(words):
            words, finish_reason = words[:limit], "length"  # one word == one token here
        chunks = [
            " ".join(words[i : i + script.words_per_chunk]) + " "
            for i in range(0, len(words), script.words_per_chunk)
        ]
        if not script.streaming:
            chunks = ["".join(chunks)]  # non-streaming model: one final delta (TDD §2)

        self.open_streams += 1
        try:
            await self.sleep(script.first_chunk_delay_seconds)
            for index, chunk in enumerate(chunks):
                if script.fail_after_chunks is not None and index == script.fail_after_chunks:
                    raise ProviderError(
                        script.failure,
                        provider=PROVIDER,
                        model=request.provider_model_id,
                        provider_request_id=f"mock-{request.request_id}",
                        diagnostics={"scripted": True, "after_chunks": index},
                    )
                if script.stall_after_chunks is not None and index == script.stall_after_chunks:
                    await self.sleep(script.stall_seconds)
                if index:
                    await self.sleep(script.chunk_delay_seconds)
                yield TextDelta(chunk)
            yield StreamCompleted(
                usage=UsageMetadata(
                    input_tokens=_count_words(request.system_prompt, request.prompt),
                    output_tokens=len(words),
                ),
                finish_reason=finish_reason,
                provider_request_id=f"mock-{request.request_id}",
            )
        finally:
            # Runs on normal end, on error, and when the consumer closes the
            # stream early (aclose), which is how cancellation will stop a run.
            self.open_streams -= 1

    async def generate(self, request: GenerationRequest, credential: SecretStr) -> GenerationResult:
        parts: list[str] = []
        # aclosing: returning from inside `async for` leaves an async generator
        # suspended, not closed, so its cleanup (for a real adapter, releasing the
        # HTTP connection) would wait for garbage collection. aclosing closes it
        # however the loop ends. The execution engine must consume streams the same way.
        async with aclosing(self.stream(request, credential)) as events:
            async for event in events:
                match event:
                    case TextDelta(text=text):
                        parts.append(text)
                    case StreamCompleted(
                        usage=usage, finish_reason=reason, provider_request_id=rid
                    ):
                        return GenerationResult("".join(parts), usage, reason, rid)
        raise ProviderError(
            ProviderErrorCode.UNKNOWN, provider=PROVIDER, model=request.provider_model_id
        )

    async def validate_credential(self, credential: SecretStr) -> CredentialValidation:
        try:
            self._check_credential(credential, model="*")
        except ProviderError as error:
            return CredentialValidation(valid=False, error=error)
        return CredentialValidation(valid=True)

    async def cancel(self, provider_request_id: str) -> CancellationOutcome:
        # The mock "provider" is in-process, so stopping the stream stops it.
        return (
            CancellationOutcome.CONFIRMED
            if provider_request_id.startswith("mock-")
            else CancellationOutcome.UNKNOWN
        )

    def _script(self, request: GenerationRequest) -> MockScript:
        script = self.scripts.get(request.provider_model_id)
        if script is None:
            raise ProviderError(
                ProviderErrorCode.MODEL_UNAVAILABLE,
                provider=PROVIDER,
                model=request.provider_model_id,
            )
        return script

    @staticmethod
    def _check_credential(credential: SecretStr, model: str) -> None:
        value = credential.get_secret_value()
        if not value or value == INVALID_CREDENTIAL:
            raise ProviderError(
                ProviderErrorCode.INVALID_CREDENTIALS, provider=PROVIDER, model=model
            )
