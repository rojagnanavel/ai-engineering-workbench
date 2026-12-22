"""Supabase access-token verification (ADR-005, TDD §9).

A Supabase access token is a JWT signed with the project's *asymmetric* signing
key. We check it ourselves on every request, without calling Supabase:

1. Size, header and algorithm: only ES256 and RS256. HS256 (Supabase's legacy
   shared secret) and "none" are refused, so no shared secret ever lives in
   this service, and an attacker can't pick the algorithm (alg confusion).
2. Signature, against the public key the token's `kid` names, from the
   project's published JWKS. The key's own algorithm must match the header.
3. Claims: issuer (this project), audience ("authenticated"), expiry, issued-at
   and subject are all required. Anonymous sessions are refused.

The JWKS is cached. A token naming an unknown `kid` (Supabase rotated keys)
triggers a refetch, at most once per cooldown, so garbage `kid`s can't turn the
verifier into a request amplifier against Supabase.
"""

import asyncio
import logging
import math
import time
from collections.abc import Callable
from typing import Any

import httpx
import jwt

from app.core.auth.verifier import AuthUnavailableError, InvalidCredentialsError, Principal

logger = logging.getLogger(__name__)

ALLOWED_ALGORITHMS = frozenset({"ES256", "RS256"})
_ASYMMETRIC_KEY_TYPES = frozenset({"EC", "RSA"})
MAX_TOKEN_CHARS = 8192
MAX_JWKS_BYTES = 64 * 1024
REQUIRED_CLAIMS = ["exp", "iat", "sub", "iss", "aud"]


def supabase_issuer(project_url: str) -> str:
    return project_url.rstrip("/") + "/auth/v1"


class JwksCache:
    """The project's public signing keys, by `kid`."""

    def __init__(
        self,
        url: str,
        *,
        ttl_seconds: float,
        refresh_cooldown_seconds: float,
        timeout_seconds: float,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._url = url
        self._ttl = ttl_seconds
        self._cooldown = refresh_cooldown_seconds
        self._timeout = timeout_seconds
        self._transport = transport
        self._clock = clock
        self._keys: dict[str, jwt.PyJWK] = {}
        self._fetched_at: float | None = None
        self._last_attempt = -math.inf
        self._lock = asyncio.Lock()

    async def get(self, kid: str) -> jwt.PyJWK:
        now = self._clock()
        stale = self._fetched_at is None or now - self._fetched_at >= self._ttl
        if stale or kid not in self._keys:
            await self._refresh()
        key = self._keys.get(kid)
        if key is None:
            if self._fetched_at is None:
                # Never managed to load any keys: we can't tell good tokens from bad.
                raise AuthUnavailableError("signing keys could not be loaded")
            raise InvalidCredentialsError("unknown signing key")
        return key

    async def _refresh(self) -> None:
        async with self._lock:
            # At most one fetch per cooldown, however many requests ask. Requests
            # that queued behind a fetch reuse its result.
            if self._clock() - self._last_attempt < self._cooldown:
                return
            self._last_attempt = self._clock()
            try:
                keys = await self._fetch()
            except (httpx.HTTPError, ValueError) as error:
                # Keep serving with the keys we have; a Supabase blip must not
                # sign everyone out. The cooldown paces the retries.
                logger.warning(
                    "jwks_refresh_failed",
                    extra={"ctx": {"error": type(error).__name__, "have_keys": bool(self._keys)}},
                )
                return
            self._keys = keys
            self._fetched_at = self._clock()
            logger.info("jwks_refreshed", extra={"ctx": {"key_ids": sorted(keys)}})

    async def _fetch(self) -> dict[str, jwt.PyJWK]:
        async with httpx.AsyncClient(
            timeout=self._timeout, transport=self._transport, follow_redirects=False
        ) as client:
            response = await client.get(self._url, headers={"Accept": "application/json"})
        response.raise_for_status()
        if len(response.content) > MAX_JWKS_BYTES:
            raise ValueError("JWKS response too large")
        document = response.json()
        if not isinstance(document, dict) or not isinstance(document.get("keys"), list):
            raise ValueError("JWKS response has no keys list")
        keys: dict[str, jwt.PyJWK] = {}
        for entry in document["keys"]:
            key = _usable_key(entry)
            if key is not None:
                keys[str(entry["kid"])] = key
        if not keys:
            raise ValueError("JWKS has no usable asymmetric signing keys")
        return keys


def _usable_key(entry: Any) -> jwt.PyJWK | None:
    """A public signing key we accept, or None (skipped, never trusted)."""
    if not isinstance(entry, dict) or not isinstance(entry.get("kid"), str):
        return None
    # Only public asymmetric keys: an "oct" (shared-secret) entry is never a
    # verification key here, whatever its "alg" says.
    if entry.get("kty") not in _ASYMMETRIC_KEY_TYPES or entry.get("use", "sig") != "sig":
        return None
    if "d" in entry:  # a private key published by mistake: refuse to use it
        return None
    try:
        key = jwt.PyJWK(entry)
    except (jwt.PyJWKError, jwt.InvalidKeyError, ValueError, TypeError):
        # One malformed entry must not break sign-in for every user.
        return None
    return key if key.algorithm_name in ALLOWED_ALGORITHMS else None


class SupabaseJwtVerifier:
    def __init__(
        self,
        *,
        issuer: str,
        audience: str,
        keys: JwksCache,
        leeway_seconds: float,
    ) -> None:
        self._issuer = issuer
        self._audience = audience
        self._keys = keys
        self._leeway = leeway_seconds

    async def verify(self, token: str) -> Principal:
        if len(token) > MAX_TOKEN_CHARS:
            raise InvalidCredentialsError("token too large")
        try:
            header = jwt.get_unverified_header(token)
        except jwt.InvalidTokenError:
            raise InvalidCredentialsError("malformed token") from None
        algorithm = header.get("alg")
        if algorithm not in ALLOWED_ALGORITHMS:
            raise InvalidCredentialsError("algorithm not allowed")
        kid = header.get("kid")
        if not isinstance(kid, str) or not kid:
            raise InvalidCredentialsError("missing key id")

        key = await self._keys.get(kid)
        if key.algorithm_name != algorithm:
            raise InvalidCredentialsError("algorithm does not match signing key")
        try:
            claims = jwt.decode(
                token,
                key=key,
                algorithms=[algorithm],
                audience=self._audience,
                issuer=self._issuer,
                leeway=self._leeway,
                options={"require": REQUIRED_CLAIMS},
            )
        except jwt.ExpiredSignatureError:
            raise InvalidCredentialsError("token expired") from None
        except jwt.InvalidTokenError as error:
            # The exception type is a safe reason; the token itself never is.
            raise InvalidCredentialsError(type(error).__name__) from None

        subject = claims.get("sub")
        if not isinstance(subject, str) or not 0 < len(subject) <= 255:
            raise InvalidCredentialsError("invalid subject")
        if claims.get("is_anonymous") is True:
            # The MVP signs in with Google or email (FR-01), never anonymously.
            raise InvalidCredentialsError("anonymous session")
        email = claims.get("email")
        return Principal(subject=subject, email=email if isinstance(email, str) and email else None)
