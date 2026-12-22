import pytest
from pydantic import ValidationError

from app.core.config import AppEnv, Settings
from tests.conftest import UNREACHABLE_DATABASE_URL, make_settings


def test_app_env_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    # Fail closed: a deploy that forgets APP_ENV must not silently become "development".
    monkeypatch.delenv("APP_ENV", raising=False)
    with pytest.raises(ValidationError, match="app_env"):
        Settings(_env_file=None, database_url=UNREACHABLE_DATABASE_URL)


def test_production_refuses_dev_auth() -> None:
    with pytest.raises(ValidationError, match="AUTH_MODE=dev is not allowed"):
        make_settings(app_env="production", auth_mode="dev")


def test_production_refuses_wildcard_cors() -> None:
    with pytest.raises(ValidationError, match="Wildcard CORS"):
        make_settings(
            app_env="production",
            auth_mode="supabase",
            supabase_url="https://example.supabase.co",
            cors_allowed_origins="*",
        )


def test_production_with_real_auth_passes_the_auth_guard() -> None:
    # Production is not deployable until a managed KMS exists (ADR-006, deferred
    # with hosting, ADR-008): the only remaining refusal is the key provider.
    with pytest.raises(ValidationError) as caught:
        make_settings(
            app_env="production", auth_mode="supabase", supabase_url="https://example.supabase.co"
        )
    errors = caught.value.errors()
    assert len(errors) == 1
    assert "CREDENTIAL_KEY_PROVIDER=local" in errors[0]["msg"]
    assert "AUTH_MODE" not in errors[0]["msg"]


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
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@localhost/db")
    settings = Settings(_env_file=None)
    assert settings.log_level == "DEBUG"


def test_database_url_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(ValidationError, match="database_url"):
        Settings(_env_file=None, app_env="test")


def test_database_url_must_use_async_driver() -> None:
    with pytest.raises(ValidationError, match=r"postgresql\+asyncpg"):
        make_settings(database_url="postgresql://u:p@localhost/db")


def test_database_password_never_appears_in_repr() -> None:
    settings = make_settings(database_url="postgresql+asyncpg://u:hunter2@localhost/db")
    assert "hunter2" not in repr(settings)
    assert "hunter2" not in str(settings.model_dump())


def test_validation_errors_do_not_echo_inputs() -> None:
    # A misconfigured deploy prints this error to its logs; it must not leak the password.
    with pytest.raises(ValidationError) as excinfo:
        make_settings(app_env="production", database_url="postgresql+asyncpg://u:hunter2@h/db")
    assert "hunter2" not in str(excinfo.value)


def test_production_refuses_mock_provider() -> None:
    with pytest.raises(ValidationError, match="MOCK_PROVIDER_ENABLED is not allowed"):
        make_settings(
            app_env="production",
            auth_mode="supabase",
            supabase_url="https://example.supabase.co",
            mock_provider_enabled=True,
        )


def test_mock_provider_is_off_by_default() -> None:
    assert make_settings().mock_provider_enabled is False
