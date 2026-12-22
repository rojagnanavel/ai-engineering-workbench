from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class Principal:
    """Who is making the request, as established by the identity provider.

    `subject` is the provider's stable user ID (the JWT `sub` claim). It is
    mapped to a local `users` row in step 2.1. It is never taken from a request
    body or query string, only from a verified credential (TDD §6).
    """

    subject: str
    email: str | None = None


class InvalidCredentialsError(Exception):
    """Raised by a verifier when a presented credential doesn't verify.

    The message is for server logs only; clients get a generic 401.
    """


class AuthUnavailableError(Exception):
    """The verifier can't decide right now (e.g. signing keys couldn't be loaded).

    Not the caller's fault, so it becomes a retryable 503, not a 401 that would
    make the frontend sign the user out.
    """


class AuthVerifier(Protocol):
    async def verify(self, token: str) -> Principal:
        """Return the principal for a valid bearer token, or raise InvalidCredentialsError.

        Raises AuthUnavailableError when validity can't be determined.

        Async because real verification may fetch signing keys (JWKS) over the network.
        """
        ...
