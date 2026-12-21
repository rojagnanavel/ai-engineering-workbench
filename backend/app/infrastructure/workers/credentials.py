"""Where a run's provider credential comes from.

Milestone 3 has only the mock provider, which needs no real key. Milestone 5
replaces this with a lookup of the user's encrypted provider connection
(ADR-006), decrypted only in the worker, only for the duration of the call.
"""

from pydantic import SecretStr

from app.application.execute_run import ClaimedRun
from app.domain.generation import ProviderError, ProviderErrorCode
from app.domain.providers import Provider


class DevCredentialSource:
    async def for_run(self, run: ClaimedRun) -> SecretStr:
        if run.provider is Provider.MOCK:
            return SecretStr("mock-dev-credential")
        raise ProviderError(
            ProviderErrorCode.INVALID_CREDENTIALS,
            provider=run.provider.value,
            model=run.provider_model_id,
            message="No credential is configured for this provider yet.",
        )
