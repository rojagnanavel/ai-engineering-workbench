"""FastAPI dependencies shared by routes.

Routes declare what they need: `principal: CurrentPrincipal`. Authentication
is then structural, because a route can't read the caller's identity without
going through verification. A route that forgets the dependency has no
principal to scope queries by, which shows up immediately in review and tests.
"""

import logging
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.auth import AuthVerifier, InvalidCredentialsError, Principal
from app.core.errors import UnauthenticatedError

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


CurrentPrincipal = Annotated[Principal, Depends(get_current_principal)]
