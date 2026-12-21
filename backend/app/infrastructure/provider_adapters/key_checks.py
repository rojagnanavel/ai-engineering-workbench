"""Shared mapping from a provider's HTTP outcome to our error codes (key checks)."""

from app.domain.generation import CredentialValidation, ProviderError, ProviderErrorCode


def status_code_error(status: int) -> ProviderErrorCode:
    if status in (401, 403):
        # 403 also covers keys that exist but can't use the API (revoked project,
        # unsupported region): either way, this key won't work here.
        return ProviderErrorCode.INVALID_CREDENTIALS
    if status == 429:
        return ProviderErrorCode.RATE_LIMITED
    if status == 408:
        return ProviderErrorCode.TIMEOUT
    if status >= 500:  # includes Anthropic's 529 "overloaded"
        return ProviderErrorCode.PROVIDER_UNAVAILABLE
    return ProviderErrorCode.UNKNOWN


def failed(provider: str, code: ProviderErrorCode) -> CredentialValidation:
    # Never the provider's own message: OpenAI's 401 text, for instance, echoes
    # part of the submitted key. Our messages are fixed text (TDD §2).
    return CredentialValidation(
        valid=False, error=ProviderError(code, provider=provider, model="*")
    )
