"""Google (Gemini API) adapter. Milestone 4: key validation only (ADR-017); generation in M5."""

import asyncio

from google import genai
from google.genai import errors, types
from pydantic import SecretStr

from app.domain.generation import CredentialValidation, ProviderErrorCode
from app.infrastructure.provider_adapters.key_checks import failed, status_code_error

PROVIDER = "google"


def _is_invalid_key(exc: errors.APIError) -> bool:
    # The Gemini API answers a bad key with 400 INVALID_ARGUMENT, reason
    # API_KEY_INVALID, rather than 401.
    return exc.code == 400 and "API_KEY_INVALID" in str(exc.details)


class GoogleAdapter:
    def __init__(self, *, timeout_seconds: float = 10.0, base_url: str | None = None) -> None:
        self._timeout = timeout_seconds
        self._base_url = base_url

    async def validate_credential(self, credential: SecretStr) -> CredentialValidation:
        """List one model: authenticated, read-only, not billed."""
        client = genai.Client(
            api_key=credential.get_secret_value(),
            http_options=types.HttpOptions(
                base_url=self._base_url, timeout=int(self._timeout * 1000)
            ),
        )
        try:
            async with asyncio.timeout(self._timeout), client.aio as aio:
                await aio.models.list(config={"page_size": 1})
        except errors.APIError as exc:
            if _is_invalid_key(exc):
                return failed(PROVIDER, ProviderErrorCode.INVALID_CREDENTIALS)
            return failed(PROVIDER, status_code_error(exc.code))
        except TimeoutError:
            return failed(PROVIDER, ProviderErrorCode.TIMEOUT)
        except Exception:
            return failed(PROVIDER, ProviderErrorCode.PROVIDER_UNAVAILABLE)
        finally:
            client.close()
        return CredentialValidation(valid=True)
