from app.core.auth.dev import DevAuthVerifier
from app.core.auth.supabase import JwksCache, SupabaseJwtVerifier, supabase_issuer
from app.core.auth.verifier import AuthVerifier
from app.core.config import AuthMode, Settings


def build_auth_verifier(settings: Settings) -> AuthVerifier:
    """Choose the verifier at startup, so misconfiguration fails before serving traffic."""
    if settings.auth_mode is AuthMode.DEV:
        return DevAuthVerifier(
            token=settings.dev_auth_token,
            subject=settings.dev_auth_subject,
            app_env=settings.app_env,
        )
    if settings.supabase_url is None:  # settings validation already refuses this
        raise RuntimeError("AUTH_MODE=supabase requires SUPABASE_URL")
    issuer = supabase_issuer(settings.supabase_url)
    return SupabaseJwtVerifier(
        issuer=issuer,
        audience=settings.auth_jwt_audience,
        keys=JwksCache(
            issuer + "/.well-known/jwks.json",
            ttl_seconds=settings.auth_jwks_cache_seconds,
            refresh_cooldown_seconds=settings.auth_jwks_refresh_cooldown_seconds,
            timeout_seconds=settings.auth_jwks_timeout_seconds,
        ),
        leeway_seconds=settings.auth_clock_skew_seconds,
    )
