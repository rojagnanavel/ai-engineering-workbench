"""FastAPI dependencies shared by routes.

Routes declare what they need: `principal: CurrentPrincipal`. Authentication
is then structural, because a route can't read the caller's identity without
going through verification. A route that forgets the dependency has no
principal to scope queries by, which shows up immediately in review and tests.
"""

import logging
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.auth import AuthUnavailableError, AuthVerifier, InvalidCredentialsError, Principal
from app.core.errors import AuthUnavailableHttpError, UnauthenticatedError
from app.domain.identity import User
from app.infrastructure.persistence.repositories.users import SqlUserRepository

logger = logging.getLogger(__name__)

# auto_error=False: we raise our own 401 in the standard envelope, instead of
# FastAPI's default 403 with a plain {"detail": ...} body.
_bearer = HTTPBearer(auto_error=False, description="Bearer access token")


async def get_current_principal(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Principal:
    if credentials is None or not credentials.credentials:
        # Covers a missing header and a non-Bearer scheme (e.g. "Basic ...").
        raise UnauthenticatedError()

    verifier: AuthVerifier = request.app.state.auth_verifier
    try:
        return await verifier.verify(credentials.credentials)
    except InvalidCredentialsError as exc:
        # The reason is logged for diagnosis; the token itself never is.
        logger.info("auth_rejected", extra={"ctx": {"reason": str(exc)}})
        raise UnauthenticatedError() from None
    except AuthUnavailableError as exc:
        logger.warning("auth_unavailable", extra={"ctx": {"reason": str(exc)}})
        raise AuthUnavailableHttpError() from None


CurrentPrincipal = Annotated[Principal, Depends(get_current_principal)]


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """One database session per request.

    The session is closed when the request ends, and anything not explicitly
    committed is rolled back. Use cases commit deliberately; nothing commits
    implicitly, so a failure halfway through never leaves half-written state.
    """
    sessions: async_sessionmaker[AsyncSession] = request.app.state.db_sessions
    async with sessions() as session:
        yield session


DbSession = Annotated[AsyncSession, Depends(get_session)]


async def get_current_user(principal: CurrentPrincipal, session: DbSession) -> User:
    """Map the verified principal to our local user, creating it on first request.

    This commits immediately: user creation is independent of whatever the
    request does next, and shouldn't be rolled back if that later step fails.
    """
    user = await SqlUserRepository(session).get_or_create_by_subject(principal.subject)
    await session.commit()
    return user


# Routes that act on user-owned data depend on this, and scope every query by user.id.
CurrentUser = Annotated[User, Depends(get_current_user)]
