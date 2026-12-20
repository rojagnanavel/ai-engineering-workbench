import pytest
from pydantic import ValidationError

from app.core.config import AppEnv, AuthMode, Settings
from tests.conftest import make_settings


def test_app_env_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    # Fail closed: a deploy that forgets APP_ENV must not silently become "development".
    monkeypatch.delenv("APP_ENV", raising=False)
    with pytest.raises(ValidationError, match="app_env"):
        Settings(_env_file=None)


def test_production_refuses_dev_auth() -> None:
    with pytest.raises(ValidationError, match="AUTH_MODE=dev is not allowed"):
        make_settings(app_env="production", auth_mode="dev")


def test_production_refuses_wildcard_cors() -> None:
    with pytest.raises(ValidationError, match="Wildcard CORS"):
        make_settings(app_env="production", auth_mode="supabase", cors_allowed_origins="*")


def test_production_with_real_auth_is_allowed() -> None:
    settings = make_settings(app_env="production", auth_mode="supabase")
    assert settings.is_production
    assert settings.auth_mode is AuthMode.SUPABASE


def test_defaults_are_safe_for_local_development() -> None:
    settings = make_settings(app_env="development")
    assert settings.app_env is AppEnv.DEVELOPMENT
    assert settings.live_providers_enabled is False  # live calls are opt-in


def test_cors_origins_accept_comma_separated_string() -> None:
    settings = make_settings(cors_allowed_origins=" http://a.test , http://b.test ,")
    assert settings.cors_allowed_origins == ["http://a.test", "http://b.test"]


def test_reads_environment_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    settings = Settings(_env_file=None)
    assert settings.log_level == "DEBUG"
