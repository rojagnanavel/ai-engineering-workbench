"""Typed application settings.

All configuration comes from environment variables (optionally a git-ignored
`.env` at the repository root). Settings are validated once at startup, so a
misconfigured deployment fails immediately instead of misbehaving later.
"""

from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# backend/app/core/config.py -> parents[3] is the repository root.
_REPO_ROOT_ENV_FILE = Path(__file__).resolve().parents[3] / ".env"


class AppEnv(StrEnum):
    DEVELOPMENT = "development"
    TEST = "test"
    PRODUCTION = "production"


class AuthMode(StrEnum):
    DEV = "dev"  # DevAuthVerifier (ADR-012), development/test only
    SUPABASE = "supabase"  # real JWT verification (Milestone 4)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_REPO_ROOT_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",  # the shared .env also holds frontend/docker variables
        frozen=True,  # settings never change after startup
    )

    # Deliberately has no default. If a deploy forgets APP_ENV, startup fails;
    # it never silently runs as "development".
    app_env: AppEnv

    auth_mode: AuthMode = AuthMode.DEV
    live_providers_enabled: bool = False

    cors_allowed_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    @field_validator("cors_allowed_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        # Accept the human-friendly "a,b" form used in .env files.
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value

    @model_validator(mode="after")
    def _production_guard(self) -> Self:
        """Fail closed: dev-only features can never run in production (ADR-012)."""
        if self.app_env is AppEnv.PRODUCTION:
            if self.auth_mode is AuthMode.DEV:
                raise ValueError("AUTH_MODE=dev is not allowed when APP_ENV=production")
            if "*" in self.cors_allowed_origins:
                raise ValueError("Wildcard CORS origin is not allowed in production")
        return self

    @property
    def is_production(self) -> bool:
        return self.app_env is AppEnv.PRODUCTION


@lru_cache
def get_settings() -> Settings:
    """Process-wide settings, read from the environment once."""
    return Settings()  # values come from the environment
