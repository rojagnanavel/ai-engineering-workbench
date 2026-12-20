from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class GenerationSettings:
    """Effective settings, already validated against the model's capabilities (step 3.3).

    None means "not sent": the adapter must not invent a default. Forwarding a
    parameter the model doesn't support is an error the validator prevents.
    """

    temperature: float | None = None
    top_p: float | None = None
    max_output_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class GenerationRequest:
    provider_model_id: str
    prompt: str
    settings: GenerationSettings
    # Correlation ID (the model run's ID), for logs and provider request metadata.
    request_id: str
    system_prompt: str | None = None


@dataclass(frozen=True, slots=True)
class UsageMetadata:
    # None means the provider didn't report it. Never 0 as a stand-in (TDD §5).
    input_tokens: int | None = None
    output_tokens: int | None = None

    def __post_init__(self) -> None:
        for name in ("input_tokens", "output_tokens"):
            value = getattr(self, name)
            if value is not None and value < 0:
                raise ValueError(f"{name} must not be negative")


@dataclass(frozen=True, slots=True)
class TextDelta:
    """The next piece of generated text."""

    text: str


@dataclass(frozen=True, slots=True)
class StreamCompleted:
    """Always the last event of a successful stream, exactly once."""

    usage: UsageMetadata | None
    finish_reason: str | None  # e.g. "stop", "length"
    provider_request_id: str | None = None


# A tagged union rather than one class with optional fields (the TDD's sketch):
# a consumer can't mistake "a delta with no text" for "the end", and the type
# checker makes `match` statements cover both cases.
StreamEvent = TextDelta | StreamCompleted


@dataclass(frozen=True, slots=True)
class GenerationResult:
    text: str
    usage: UsageMetadata | None
    finish_reason: str | None
    provider_request_id: str | None = None
