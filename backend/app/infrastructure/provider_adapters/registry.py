"""Adapter lookup by provider (TDD §2: "a provider registry keyed by the provider enum")."""

from collections.abc import Mapping

from app.core.config import Settings
from app.domain.generation import ProviderAdapter
from app.domain.providers import Provider
from app.domain.providers.connections import CredentialValidator
from app.infrastructure.provider_adapters.anthropic_adapter import AnthropicAdapter
from app.infrastructure.provider_adapters.google_adapter import GoogleAdapter
from app.infrastructure.provider_adapters.mock import MockAdapter
from app.infrastructure.provider_adapters.openai_adapter import OpenAIAdapter


class AdapterNotConfiguredError(LookupError):
    """No adapter for this provider in this deployment (e.g. mock in production)."""


class AdapterRegistry:
    def __init__(self, adapters: Mapping[Provider, ProviderAdapter]) -> None:
        self._adapters = dict(adapters)

    def get(self, provider: Provider) -> ProviderAdapter:
        try:
            return self._adapters[provider]
        except KeyError:
            raise AdapterNotConfiguredError(
                f"no adapter configured for provider {provider}"
            ) from None

    @property
    def providers(self) -> frozenset[Provider]:
        return frozenset(self._adapters)


def build_adapter_registry(settings: Settings) -> AdapterRegistry:
    adapters: dict[Provider, ProviderAdapter] = {}
    if settings.mock_provider_enabled:
        adapters[Provider.MOCK] = MockAdapter()
    # OpenAI, Anthropic and Google adapters are registered here in Milestone 5,
    # behind LIVE_PROVIDERS_ENABLED.
    return AdapterRegistry(adapters)


def build_credential_validators(settings: Settings) -> dict[Provider, CredentialValidator]:
    """Which providers can have keys checked, and so connected, in this deployment.

    Real providers need LIVE_PROVIDERS_ENABLED: a key check is free, but it
    is still an outbound call to a third party (TDD §10: live calls opt-in).
    """
    validators: dict[Provider, CredentialValidator] = {}
    if settings.mock_provider_enabled:
        validators[Provider.MOCK] = MockAdapter()
    if settings.live_providers_enabled:
        timeout = settings.provider_key_check_timeout_seconds
        validators[Provider.OPENAI] = OpenAIAdapter(timeout_seconds=timeout)
        validators[Provider.ANTHROPIC] = AnthropicAdapter(timeout_seconds=timeout)
        validators[Provider.GOOGLE] = GoogleAdapter(timeout_seconds=timeout)
    return validators
