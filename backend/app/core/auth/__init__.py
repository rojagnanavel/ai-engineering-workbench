"""Authentication boundary (ADR-005, ADR-012).

Business code depends only on `Principal` and the `AuthVerifier` protocol, never
on a vendor SDK. Swapping the dev verifier for Supabase JWT verification
(Milestone 4) changes one factory function, not every route.
"""

from app.core.auth.verifier import (
    AuthUnavailableError,
    AuthVerifier,
    InvalidCredentialsError,
    Principal,
)

__all__ = ["AuthUnavailableError", "AuthVerifier", "InvalidCredentialsError", "Principal"]
