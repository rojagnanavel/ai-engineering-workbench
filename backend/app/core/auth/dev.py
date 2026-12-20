"""DevAuthVerifier: a stand-in identity provider for development and tests (ADR-012).

It accepts exactly one static bearer token and maps it to one fixed subject.
Everything downstream (the current-principal dependency, ownership checks,
401 handling) is the real code path; only *verification* is stubbed.

Defence in depth: the settings validator already refuses AUTH_MODE=dev in
production, and this class refuses to be constructed there as well. Removing
one guard by mistake doesn't silently expose the stub.
"""

import hmac

from pydantic import SecretStr

from app.core.auth.verifier import InvalidCredentialsError, Principal
from app.core.config import AppEnv


class DevAuthVerifier:
    def __init__(self, *, token: SecretStr, subject: str, app_env: AppEnv) -> None:
        if app_env is AppEnv.PRODUCTION:
            raise RuntimeError("DevAuthVerifier must never be used in production")
        self._token = token.get_secret_value().encode()
        self._principal = Principal(subject=subject, email=f"{subject}@dev.local")

    async def verify(self, token: str) -> Principal:
        # Constant-time comparison: a plain == leaks, through timing, how many
        # leading characters matched. It's harmless for a dev token, but this
        # is the pattern every real secret comparison must follow.
        if not hmac.compare_digest(token.encode(), self._token):
            raise InvalidCredentialsError("dev token mismatch")
        return self._principal
