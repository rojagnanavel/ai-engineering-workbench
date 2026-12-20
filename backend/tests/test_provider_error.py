import pytest

from app.domain.generation import ErrorCategory, ProviderError, ProviderErrorCode


@pytest.mark.parametrize("code", list(ProviderErrorCode))
def test_every_code_has_safe_defaults(code: ProviderErrorCode) -> None:
    error = ProviderError(code, provider="p", model="m")
    assert error.message and error.category in set(ErrorCategory)


@pytest.mark.parametrize(
    ("code", "retryable"),
    [
        (ProviderErrorCode.INVALID_CREDENTIALS, False),
        (ProviderErrorCode.INVALID_REQUEST, False),
        (ProviderErrorCode.RATE_LIMITED, True),
        (ProviderErrorCode.TIMEOUT, True),
        (ProviderErrorCode.PROVIDER_UNAVAILABLE, True),
        (ProviderErrorCode.CONTENT_REFUSED, False),
        (ProviderErrorCode.CANCELLED, False),
        (ProviderErrorCode.UNKNOWN, False),  # TDD §2: unknown failures are not retried
    ],
)
def test_default_retryability_follows_the_tdd(code: ProviderErrorCode, retryable: bool) -> None:
    assert ProviderError(code, provider="p", model="m").retryable is retryable


def test_overrides_and_serialisation() -> None:
    error = ProviderError(
        ProviderErrorCode.RATE_LIMITED,
        provider="openai",
        model="x",
        retry_after_seconds=12.5,
        provider_request_id="req_1",
        diagnostics={"http_status": 429},
    )
    assert error.to_dict() == {
        "code": "rate_limited",
        "category": "transient",
        "message": "The provider's rate limit was reached. Try again shortly.",
        "retryable": True,
        "retry_after_seconds": 12.5,
        "provider": "openai",
        "model": "x",
        "provider_request_id": "req_1",
        "diagnostics": {"http_status": 429},
    }
