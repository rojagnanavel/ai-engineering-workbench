"""Supabase access-token verification (step 4.5, ADR-005, TDD §9).

Tests sign tokens with keys they generate, and serve the JWKS from an in-memory
transport, so no Supabase project is needed and nothing leaves the machine.
"""

import asyncio
import json
import time
from collections.abc import Callable
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from jwt.algorithms import ECAlgorithm, RSAAlgorithm

from app.api.deps import CurrentPrincipal
from app.core.auth import AuthUnavailableError, InvalidCredentialsError, Principal
from app.core.auth.factory import build_auth_verifier
from app.core.auth.supabase import JwksCache, SupabaseJwtVerifier, supabase_issuer
from app.main import create_app
from tests.conftest import make_settings

PROJECT = "https://abcdefghij.supabase.co"
ISSUER = supabase_issuer(PROJECT)
JWKS_URL = ISSUER + "/.well-known/jwks.json"
SUBJECT = "6f1c1e9a-0000-4000-8000-000000000001"

EC_KEY = ec.generate_private_key(ec.SECP256R1())
RSA_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
ATTACKER_EC = ec.generate_private_key(ec.SECP256R1())
ATTACKER_RSA = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def ec_jwk(key: ec.EllipticCurvePrivateKey, kid: str) -> dict[str, Any]:
    return {
        **ECAlgorithm.to_jwk(key.public_key(), as_dict=True),
        "kid": kid,
        "alg": "ES256",
        "use": "sig",
    }


def rsa_jwk(key: rsa.RSAPrivateKey, kid: str) -> dict[str, Any]:
    return {
        **RSAAlgorithm.to_jwk(key.public_key(), as_dict=True),
        "kid": kid,
        "alg": "RS256",
        "use": "sig",
    }


class FakeJwks:
    """Serves a JWKS document; counts fetches; can be switched off."""

    def __init__(self, *keys: dict[str, Any]) -> None:
        self.keys = list(keys)
        self.fetches = 0
        self.down = False

    async def handler(self, request: httpx.Request) -> httpx.Response:
        assert str(request.url) == JWKS_URL
        self.fetches += 1
        # A real network round trip yields to the event loop; without this
        # pause, "concurrent" requests would actually run one after another.
        await asyncio.sleep(0.01)
        if self.down:
            return httpx.Response(503)
        return httpx.Response(200, json={"keys": self.keys})


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def make_verifier(
    jwks: FakeJwks, clock: Callable[[], float] | None = None, leeway: float = 30
) -> SupabaseJwtVerifier:
    return SupabaseJwtVerifier(
        issuer=ISSUER,
        audience="authenticated",
        keys=JwksCache(
            JWKS_URL,
            ttl_seconds=600,
            refresh_cooldown_seconds=30,
            timeout_seconds=5,
            transport=httpx.MockTransport(jwks.handler),
            clock=clock or Clock(),
        ),
        leeway_seconds=leeway,
    )


def claims(**overrides: Any) -> dict[str, Any]:
    now = int(time.time())
    base: dict[str, Any] = {
        "iss": ISSUER,
        "aud": "authenticated",
        "sub": SUBJECT,
        "email": "alice@example.com",
        "role": "authenticated",
        "iat": now,
        "exp": now + 3600,
        "is_anonymous": False,
    }
    base.update(overrides)
    return {k: v for k, v in base.items() if v is not None}


def sign(
    payload: dict[str, Any], key: Any = EC_KEY, alg: str = "ES256", kid: str | None = "ec-1"
) -> str:
    headers = {"kid": kid} if kid is not None else {}
    return jwt.encode(payload, key, algorithm=alg, headers=headers)


async def rejected(verifier: SupabaseJwtVerifier, token: str) -> str:
    with pytest.raises(InvalidCredentialsError) as caught:
        await verifier.verify(token)
    return str(caught.value)


# --- accepted ------------------------------------------------------------------------------


async def test_a_valid_es256_token_yields_the_principal() -> None:
    verifier = make_verifier(FakeJwks(ec_jwk(EC_KEY, "ec-1")))
    assert await verifier.verify(sign(claims())) == Principal(SUBJECT, "alice@example.com")


async def test_a_valid_rs256_token_is_accepted_too() -> None:
    verifier = make_verifier(FakeJwks(rsa_jwk(RSA_KEY, "rsa-1")))
    token = sign(claims(email=None), RSA_KEY, "RS256", "rsa-1")
    assert await verifier.verify(token) == Principal(SUBJECT, None)


async def test_small_clock_differences_are_tolerated() -> None:
    verifier = make_verifier(FakeJwks(ec_jwk(EC_KEY, "ec-1")), leeway=30)
    now = int(time.time())
    assert await verifier.verify(sign(claims(exp=now - 10)))  # expired 10 s ago
    assert await verifier.verify(sign(claims(iat=now + 10)))  # issued 10 s "in the future"


# --- rejected: claims ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"exp": int(time.time()) - 120}, "token expired"),
        ({"iat": int(time.time()) + 600}, "ImmatureSignatureError"),
        ({"iss": "https://other-project.supabase.co/auth/v1"}, "InvalidIssuerError"),
        ({"aud": "anon"}, "InvalidAudienceError"),
        ({"exp": None}, "MissingRequiredClaimError"),
        ({"iat": None}, "MissingRequiredClaimError"),
        ({"sub": None}, "MissingRequiredClaimError"),
        ({"aud": None}, "MissingRequiredClaimError"),
        ({"sub": ""}, "invalid subject"),
        ({"sub": "x" * 256}, "invalid subject"),
        ({"is_anonymous": True}, "anonymous session"),
    ],
)
async def test_bad_claims_are_rejected(overrides: dict[str, Any], reason: str) -> None:
    verifier = make_verifier(FakeJwks(ec_jwk(EC_KEY, "ec-1")))
    assert await rejected(verifier, sign(claims(**overrides))) == reason


# --- rejected: signature and algorithm ----------------------------------------------------


async def test_a_token_signed_by_another_key_with_a_known_kid_is_rejected() -> None:
    verifier = make_verifier(FakeJwks(ec_jwk(EC_KEY, "ec-1")))
    assert await rejected(verifier, sign(claims(), ATTACKER_EC)) == "InvalidSignatureError"


async def test_alg_none_is_rejected() -> None:
    verifier = make_verifier(FakeJwks(ec_jwk(EC_KEY, "ec-1")))
    unsigned = jwt.encode(claims(), "", algorithm="none", headers={"kid": "ec-1"})
    assert await rejected(verifier, unsigned) == "algorithm not allowed"


async def test_hs256_signed_with_the_public_key_is_rejected() -> None:
    """The classic algorithm-confusion attack: HMAC keyed with the *public* key."""
    verifier = make_verifier(FakeJwks(rsa_jwk(RSA_KEY, "rsa-1")))
    public_pem = RSA_KEY.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    header = {"alg": "HS256", "typ": "JWT", "kid": "rsa-1"}
    forged = _hmac_token(header, claims(), public_pem)
    assert await rejected(verifier, forged) == "algorithm not allowed"


async def test_a_header_algorithm_that_does_not_match_the_key_is_rejected() -> None:
    verifier = make_verifier(FakeJwks(ec_jwk(EC_KEY, "ec-1")))
    token = sign(claims(), ATTACKER_RSA, "RS256", "ec-1")  # RS256, but kid names an EC key
    assert await rejected(verifier, token) == "algorithm does not match signing key"


@pytest.mark.parametrize(
    ("token", "reason"),
    [
        ("not-a-jwt", "malformed token"),
        ("a.b.c", "malformed token"),
        ("x" * 9000, "token too large"),
    ],
)
async def test_malformed_tokens_are_rejected(token: str, reason: str) -> None:
    verifier = make_verifier(FakeJwks(ec_jwk(EC_KEY, "ec-1")))
    assert await rejected(verifier, token) == reason


async def test_a_token_without_a_kid_is_rejected() -> None:
    verifier = make_verifier(FakeJwks(ec_jwk(EC_KEY, "ec-1")))
    assert await rejected(verifier, sign(claims(), kid=None)) == "missing key id"


# --- the key set ---------------------------------------------------------------------------


async def test_unusable_entries_in_the_jwks_are_never_trusted() -> None:
    private_jwk = {**ECAlgorithm.to_jwk(ATTACKER_EC, as_dict=True), "kid": "leaked", "alg": "ES256"}
    jwks = FakeJwks(
        {"kty": "oct", "kid": "shared", "k": "c2VjcmV0", "alg": "HS256"},  # shared secret
        private_jwk,  # a private key published by mistake
        {**ec_jwk(EC_KEY, "enc-1"), "use": "enc"},  # encryption key, not signing
        {"kty": "EC", "crv": "P-256", "x": "bad", "y": "bad", "kid": "broken"},
        ec_jwk(EC_KEY, "ec-1"),
    )
    verifier = make_verifier(jwks)
    assert await verifier.verify(sign(claims()))
    assert await rejected(verifier, sign(claims(), ATTACKER_EC, kid="leaked")) == (
        "unknown signing key"
    )
    assert await rejected(verifier, sign(claims(), EC_KEY, kid="enc-1")) == "unknown signing key"


async def test_rotated_keys_are_picked_up_on_the_first_unknown_kid() -> None:
    jwks = FakeJwks(ec_jwk(EC_KEY, "ec-1"))
    clock = Clock()
    verifier = make_verifier(jwks, clock)
    assert await verifier.verify(sign(claims()))
    clock.now += 60  # past the cooldown, well within the cache lifetime
    jwks.keys = [ec_jwk(EC_KEY, "ec-1"), rsa_jwk(RSA_KEY, "rsa-2")]  # Supabase adds a key
    assert await verifier.verify(sign(claims(), RSA_KEY, "RS256", "rsa-2"))
    assert jwks.fetches == 2


async def test_unknown_kids_cannot_make_us_hammer_supabase() -> None:
    jwks = FakeJwks(ec_jwk(EC_KEY, "ec-1"))
    clock = Clock()
    verifier = make_verifier(jwks, clock)
    await verifier.verify(sign(claims()))
    for i in range(50):
        await rejected(verifier, sign(claims(), ATTACKER_EC, kid=f"junk-{i}"))
    assert jwks.fetches == 1  # all within the 30 s cooldown
    clock.now += 31
    await rejected(verifier, sign(claims(), ATTACKER_EC, kid="junk-again"))
    assert jwks.fetches == 2


async def test_concurrent_requests_on_a_cold_cache_fetch_once() -> None:
    jwks = FakeJwks(ec_jwk(EC_KEY, "ec-1"))
    verifier = make_verifier(jwks)
    token = sign(claims())
    results = await asyncio.gather(*(verifier.verify(token) for _ in range(20)))
    assert all(r.subject == SUBJECT for r in results)
    assert jwks.fetches == 1


async def test_cached_keys_keep_working_through_a_supabase_outage() -> None:
    jwks = FakeJwks(ec_jwk(EC_KEY, "ec-1"))
    clock = Clock()
    verifier = make_verifier(jwks, clock)
    await verifier.verify(sign(claims()))
    jwks.down = True
    clock.now += 700  # cache is stale; the refresh fails
    assert await verifier.verify(sign(claims()))
    assert jwks.fetches == 2


async def test_no_keys_at_all_is_unavailable_not_unauthenticated() -> None:
    jwks = FakeJwks(ec_jwk(EC_KEY, "ec-1"))
    jwks.down = True
    clock = Clock()
    verifier = make_verifier(jwks, clock)
    with pytest.raises(AuthUnavailableError):
        await verifier.verify(sign(claims()))
    jwks.down = False
    clock.now += 31
    assert await verifier.verify(sign(claims()))


async def test_a_jwks_with_only_shared_secrets_counts_as_no_keys() -> None:
    jwks = FakeJwks({"kty": "oct", "kid": "shared", "k": "c2VjcmV0", "alg": "HS256"})
    with pytest.raises(AuthUnavailableError):
        await make_verifier(jwks).verify(sign(claims()))


# --- settings and wiring -------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://abcdefghij.supabase.co",  # plain http
        "https://abcdefghij.supabase.co/auth/v1",  # issuer, not project URL
        "https://abcdefghij.supabase.co?x=1",
        "ftp://abcdefghij.supabase.co",
    ],
)
def test_bad_project_urls_are_refused_at_startup(url: str) -> None:
    with pytest.raises(ValueError, match="SUPABASE_URL"):
        make_settings(auth_mode="supabase", supabase_url=url)


def test_local_supabase_over_http_is_allowed() -> None:
    settings = make_settings(auth_mode="supabase", supabase_url="http://127.0.0.1:54321/")
    assert settings.supabase_url == "http://127.0.0.1:54321"


def test_the_factory_builds_a_verifier_for_the_projects_issuer() -> None:
    verifier = build_auth_verifier(make_settings(auth_mode="supabase", supabase_url=PROJECT + "/"))
    assert isinstance(verifier, SupabaseJwtVerifier)
    assert verifier._issuer == "https://abcdefghij.supabase.co/auth/v1"


def protected_app(verifier: SupabaseJwtVerifier) -> FastAPI:
    app = create_app(make_settings())
    app.state.auth_verifier = verifier

    @app.get("/_test/whoami")
    async def whoami(principal: CurrentPrincipal) -> dict[str, str | None]:
        return {"subject": principal.subject, "email": principal.email}

    return app


def test_end_to_end_through_the_api_dependency() -> None:
    jwks = FakeJwks(ec_jwk(EC_KEY, "ec-1"))
    with TestClient(protected_app(make_verifier(jwks))) as client:
        ok = client.get("/_test/whoami", headers={"Authorization": f"Bearer {sign(claims())}"})
        bad = client.get(
            "/_test/whoami", headers={"Authorization": f"Bearer {sign(claims(), ATTACKER_EC)}"}
        )
        jwks.down = True
    assert ok.status_code == 200 and ok.json()["subject"] == SUBJECT
    assert bad.status_code == 401 and bad.json()["error"]["code"] == "unauthenticated"


def test_keys_unavailable_is_a_retryable_503_not_a_sign_out() -> None:
    jwks = FakeJwks()
    jwks.down = True
    with TestClient(protected_app(make_verifier(jwks))) as client:
        response = client.get(
            "/_test/whoami", headers={"Authorization": f"Bearer {sign(claims())}"}
        )
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "auth_unavailable"
    assert response.headers["Retry-After"] == "30"


# --- helpers -------------------------------------------------------------------------------


def _hmac_token(header: dict[str, Any], payload: dict[str, Any], secret: bytes) -> str:
    """Build an HS256 token by hand (PyJWT itself refuses PEM keys as HMAC secrets)."""
    import base64
    import hashlib
    import hmac

    def b64(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

    signing_input = f"{b64(json.dumps(header).encode())}.{b64(json.dumps(payload).encode())}"
    signature = hmac.new(secret, signing_input.encode(), hashlib.sha256).digest()
    return f"{signing_input}.{b64(signature)}"
