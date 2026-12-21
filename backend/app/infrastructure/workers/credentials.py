"""Where a run's provider credential comes from (FR-03, ADR-006, TDD §9).

The worker decrypts the run *owner's* stored key, and only just before the
provider call: `run.user_id` comes from the claimed run row, never from a
client. The plaintext lives in a SecretStr for the duration of the call and is
never stored or logged.

Every failure raises ProviderError *before* the run is marked submitted, so a
run that never reached the provider is never treated as possibly billed.
"""

import logging

from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.application.execute_run import ClaimedRun
from app.domain.generation import ProviderError, ProviderErrorCode
from app.domain.providers import ConnectionStatus, requires_connection
from app.domain.providers.credentials import (
    CredentialCipher,
    CredentialContext,
    CredentialDecryptionError,
)
from app.infrastructure.persistence.repositories.provider_connections import (
    SqlProviderConnectionRepository,
)

logger = logging.getLogger(__name__)

# The mock adapter accepts any credential except "mock-invalid" (ADR-012).
MOCK_CREDENTIAL = SecretStr("mock-dev-credential")


def _error(run: ClaimedRun, code: ProviderErrorCode, message: str) -> ProviderError:
    return ProviderError(
        code, provider=run.provider.value, model=run.provider_model_id, message=message
    )


class StoredCredentialSource:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], cipher: CredentialCipher | None
    ) -> None:
        self._sessions = sessions
        self._cipher = cipher

    async def for_run(self, run: ClaimedRun) -> SecretStr:
        if not requires_connection(run.provider):
            return MOCK_CREDENTIAL
        if self._cipher is None:
            raise _error(
                run,
                ProviderErrorCode.PROVIDER_UNAVAILABLE,
                "Provider keys aren't configured on this server.",
            )

        # A short session of its own: no transaction stays open during the call.
        async with self._sessions() as session:
            connections = SqlProviderConnectionRepository(session, run.user_id)
            connection = await connections.get(run.provider)
            stored = await connections.get_encrypted(run.provider)
        if connection is None or stored is None:
            raise _error(
                run,
                ProviderErrorCode.INVALID_CREDENTIALS,
                "No API key is connected for this provider. Add one in your provider settings.",
            )
        if connection.status is ConnectionStatus.INVALID:
            raise _error(
                run,
                ProviderErrorCode.INVALID_CREDENTIALS,
                "The provider rejected your saved API key. Replace it in your provider settings.",
            )

        try:
            return await self._cipher.decrypt(stored, CredentialContext(run.user_id, run.provider))
        except CredentialDecryptionError:
            # An operator problem (a master key removed or changed), not the
            # user's: log it for operators, and give the user the fix they can do.
            logger.error(
                "credential_decryption_failed",
                extra={"ctx": {"run_id": str(run.id), "provider": run.provider.value}},
            )
            raise _error(
                run,
                ProviderErrorCode.INVALID_CREDENTIALS,
                "Your saved API key couldn't be read. Re-enter it in your provider settings.",
            ) from None
