"""The application-owned provider contract (TDD §2, ADR-002).

The execution engine talks only to these types. Each provider adapter maps them
to its SDK and back, so no SDK type, exception or raw payload crosses this line.
"""

from app.domain.generation.adapter import (
    CancellationOutcome,
    CredentialValidation,
    ProviderAdapter,
)
from app.domain.generation.errors import ErrorCategory, ProviderError, ProviderErrorCode
from app.domain.generation.types import (
    GenerationRequest,
    GenerationResult,
    GenerationSettings,
    StreamCompleted,
    StreamEvent,
    TextDelta,
    UsageMetadata,
)

__all__ = [
    "CancellationOutcome",
    "CredentialValidation",
    "ErrorCategory",
    "GenerationRequest",
    "GenerationResult",
    "GenerationSettings",
    "ProviderAdapter",
    "ProviderError",
    "ProviderErrorCode",
    "StreamCompleted",
    "StreamEvent",
    "TextDelta",
    "UsageMetadata",
]
