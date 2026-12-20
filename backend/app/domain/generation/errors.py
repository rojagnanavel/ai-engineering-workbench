"""Normalised provider errors (TDD §2 "Agreed normalised error model")."""

from enum import StrEnum
from typing import Any


class ErrorCategory(StrEnum):
    """Coarse grouping for the UI: what can the user do about it?"""

    ACTION_REQUIRED = "action_required"  # fix the key, the model choice or the request
    TRANSIENT = "transient"  # may work if tried again later
    CONTENT = "content"  # the provider declined the content
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"


class ProviderErrorCode(StrEnum):
    INVALID_CREDENTIALS = "invalid_credentials"
    RATE_LIMITED = "rate_limited"
    TIMEOUT = "timeout"
    MODEL_UNAVAILABLE = "model_unavailable"  # not found, or this account can't use it
    INVALID_REQUEST = "invalid_request"  # includes unsupported parameters
    PROVIDER_UNAVAILABLE = "provider_unavailable"  # provider-side 5xx / overloaded
    CONTENT_REFUSED = "content_refused"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"


# code -> (category, retryable by default, safe default message)
_DEFAULTS: dict[ProviderErrorCode, tuple[ErrorCategory, bool, str]] = {
    ProviderErrorCode.INVALID_CREDENTIALS: (
        ErrorCategory.ACTION_REQUIRED,
        False,
        "The provider rejected the API key. Check or replace it in your provider settings.",
    ),
    ProviderErrorCode.RATE_LIMITED: (
        ErrorCategory.TRANSIENT,
        True,
        "The provider's rate limit was reached. Try again shortly.",
    ),
    ProviderErrorCode.TIMEOUT: (
        ErrorCategory.TRANSIENT,
        True,
        "The provider did not respond in time.",
    ),
    ProviderErrorCode.MODEL_UNAVAILABLE: (
        ErrorCategory.ACTION_REQUIRED,
        False,
        "This model isn't available to your provider account.",
    ),
    ProviderErrorCode.INVALID_REQUEST: (
        ErrorCategory.ACTION_REQUIRED,
        False,
        "The provider rejected the request. Check the prompt and settings.",
    ),
    ProviderErrorCode.PROVIDER_UNAVAILABLE: (
        ErrorCategory.TRANSIENT,
        True,
        "The provider is temporarily unavailable.",
    ),
    ProviderErrorCode.CONTENT_REFUSED: (
        ErrorCategory.CONTENT,
        False,
        "The provider declined to generate a response for this content.",
    ),
    ProviderErrorCode.CANCELLED: (ErrorCategory.CANCELLED, False, "The run was cancelled."),
    ProviderErrorCode.UNKNOWN: (
        ErrorCategory.UNKNOWN,
        False,
        "The provider returned an unexpected error.",
    ),
}


class ProviderError(Exception):
    """The only exception type an adapter may let escape.

    `message` is safe to show users and store: adapters build it from fixed text,
    never from raw provider payloads, which may echo the prompt or include keys.

    `retryable` says whether the *failure* is transient. Whether to actually retry
    is the execution engine's decision, because it also depends on whether the
    request may have reached the provider (ADR-014, TDD §7): a timeout after
    submission is retryable in principle, but retrying could bill twice.
    """

    def __init__(
        self,
        code: ProviderErrorCode,
        *,
        provider: str,
        model: str,
        message: str | None = None,
        retryable: bool | None = None,
        retry_after_seconds: float | None = None,
        provider_request_id: str | None = None,
        diagnostics: dict[str, Any] | None = None,
    ) -> None:
        category, default_retryable, default_message = _DEFAULTS[code]
        self.code = code
        self.category = category
        self.message = message or default_message
        self.retryable = default_retryable if retryable is None else retryable
        self.retry_after_seconds = retry_after_seconds
        self.provider = provider
        self.model = model
        self.provider_request_id = provider_request_id
        # Allowlisted, small, already-redacted fields only (e.g. HTTP status).
        self.diagnostics = diagnostics or {}
        super().__init__(f"{provider}/{model}: {code}: {self.message}")

    def to_dict(self) -> dict[str, Any]:
        """The shape stored in model_runs.error and sent to clients."""
        return {
            "code": self.code.value,
            "category": self.category.value,
            "message": self.message,
            "retryable": self.retryable,
            "retry_after_seconds": self.retry_after_seconds,
            "provider": self.provider,
            "model": self.model,
            "provider_request_id": self.provider_request_id,
            "diagnostics": self.diagnostics,
        }
