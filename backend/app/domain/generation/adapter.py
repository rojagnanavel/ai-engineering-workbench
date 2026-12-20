"""The ProviderAdapter port. Concrete adapters live in app.infrastructure.provider_adapters."""

from collections.abc import AsyncGenerator
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from pydantic import SecretStr

from app.domain.generation.errors import ProviderError
from app.domain.generation.types import GenerationRequest, GenerationResult, StreamEvent


class CancellationOutcome(StrEnum):
    """What a provider-side cancel achieved (TDD §7: never promise more than this)."""

    CONFIRMED = "confirmed"  # the provider acknowledged the cancellation
    UNSUPPORTED = "unsupported"  # the provider has no way to cancel
    UNKNOWN = "unknown"  # we asked; the provider may still finish (and bill)


@dataclass(frozen=True, slots=True)
class CredentialValidation:
    valid: bool
    error: ProviderError | None = None


class ProviderAdapter(Protocol):
    """One provider. Every method raises only ProviderError.

    The credential is a SecretStr so that it can't be logged by accident: its
    repr is '**********'. Adapters read it with get_secret_value() at the SDK call
    and never store it.
    """

    def stream(
        self, request: GenerationRequest, credential: SecretStr
    ) -> AsyncGenerator[StreamEvent]:
        """Yield TextDelta events, then exactly one StreamCompleted.

        A model without streaming yields its whole text as one delta (TDD §2).
        An async *generator*, not just an iterator, because the contract needs
        aclose(): closing early (the run was cancelled) must stop the underlying
        request. Consumers use `async with contextlib.aclosing(...)`.
        """
        ...

    async def generate(self, request: GenerationRequest, credential: SecretStr) -> GenerationResult:
        """Non-streaming convenience: the whole result at once."""
        ...

    async def validate_credential(self, credential: SecretStr) -> CredentialValidation: ...

    async def cancel(self, provider_request_id: str) -> CancellationOutcome: ...
