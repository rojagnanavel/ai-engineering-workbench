from app.core.auth.dev import DevAuthVerifier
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
    # Fail closed: until Supabase verification exists (Milestone 4), the
    # supabase mode refuses to start rather than accepting every request.
    raise NotImplementedError("AUTH_MODE=supabase is implemented in Milestone 4")
