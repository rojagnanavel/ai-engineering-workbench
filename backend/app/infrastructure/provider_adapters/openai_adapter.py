"""OpenAI adapter. Milestone 4: key validation only (ADR-017); generation in M5."""

import asyncio

import openai
from pydantic import SecretStr

from app.domain.generation import CredentialValidation, ProviderErrorCode
from app.infrastructure.provider_adapters.key_checks import failed, status_code_error

PROVIDER = "openai"


class OpenAIAdapter:
    def __init__(self, *, timeout_seconds: float = 10.0, base_url: str | None = None) -> None:
        self._timeout = timeout_seconds
        self._base_url = base_url  # tests point this at a local fake

    async def validate_credential(self, credential: SecretStr) -> CredentialValidation:
        """List models: authenticated, read-only, not billed."""
        try:
            async with asyncio.timeout(self._timeout):
                async with openai.AsyncOpenAI(
                    api_key=credential.get_secret_value(),
                    base_url=self._base_url,
                    timeout=self._timeout,
                    max_retries=0,  # a user is waiting; they can retry
                ) as client:
                    await client.models.list()
        except openai.APIStatusError as exc:
            return failed(PROVIDER, status_code_error(exc.status_code))
        except (openai.APITimeoutError, TimeoutError):
            return failed(PROVIDER, ProviderErrorCode.TIMEOUT)
        except openai.APIConnectionError:
            return failed(PROVIDER, ProviderErrorCode.PROVIDER_UNAVAILABLE)
        except openai.OpenAIError:
            return failed(PROVIDER, ProviderErrorCode.UNKNOWN)
        return CredentialValidation(valid=True)
