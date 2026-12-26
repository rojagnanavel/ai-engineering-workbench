"""Typed application settings.

All configuration comes from environment variables (optionally a git-ignored
`.env` at the repository root). Settings are validated once at startup, so a
misconfigured deployment fails immediately instead of misbehaving later.
"""

import base64
import binascii
import os
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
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
        # A startup ValidationError would otherwise print every raw input value,
        # including the database password, into crash logs.
        hide_input_in_errors=True,
    )

    # Deliberately has no default. If a deploy forgets APP_ENV, startup fails;
    # it never silently runs as "development".
    app_env: AppEnv

    auth_mode: AuthMode = AuthMode.DEV
    # Used only when AUTH_MODE=dev (ADR-012). Not a real secret: it unlocks a
    # fixed local identity in development and is refused in production.
    dev_auth_token: SecretStr = SecretStr("dev-local-token")
    dev_auth_subject: str = Field(default="dev-user", min_length=1, max_length=255)
    # AUTH_MODE=supabase only (ADR-005): the project URL, e.g.
    # https://<ref>.supabase.co. Tokens must come from this project's issuer.
    # Public, not a secret; the anon/service keys are never needed here.
    supabase_url: str | None = None
    auth_jwt_audience: str = Field(default="authenticated", min_length=1)
    # Signing keys are cached, and refetched early only for an unknown key id,
    # at most once per cooldown.
    auth_jwks_cache_seconds: float = Field(default=600.0, ge=60, le=86400)
    auth_jwks_refresh_cooldown_seconds: float = Field(default=30.0, ge=1, le=3600)
    auth_jwks_timeout_seconds: float = Field(default=5.0, gt=0, le=30)
    # Tolerated clock difference for exp/iat checks. Small: tokens live ~1 hour.
    auth_clock_skew_seconds: float = Field(default=30.0, ge=0, le=120)
    live_providers_enabled: bool = False
    # Deterministic mock models (ADR-012). Off unless set: a deployment that
    # forgets this flag never shows fake models. Refused in production.
    mock_provider_enabled: bool = False

    # Execution limits (FR-04, TDD §9 abuse protection). Configurable, never unbounded.
    max_models_per_execution: int = Field(default=5, ge=1, le=10)
    # Applies to the prompt and to the system prompt, each.
    max_prompt_chars: int = Field(default=50_000, ge=1, le=500_000)
    # Room for both prompts at their limit, even with every character escaped.
    max_request_body_bytes: int = Field(default=1_048_576, ge=1024, le=20_971_520)
    # Per user: how often experiments may be started, and how many executions
    # may be queued or running at once (each can hold several model runs).
    experiment_starts_per_minute: int = Field(default=30, ge=1, le=600)
    max_active_executions_per_user: int = Field(default=5, ge=1, le=100)

    cors_allowed_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    # SecretStr keeps the password out of repr(), logs and tracebacks. Read it
    # with .get_secret_value() only where the engine is created.
    database_url: SecretStr
    db_pool_size: int = Field(default=5, ge=1, le=50)
    db_max_overflow: int = Field(default=5, ge=0, le=50)
    # Bounds how long a request waits for a free pooled connection, and how long
    # a connection attempt may take. Fail fast rather than pile up requests.
    db_pool_timeout_seconds: float = Field(default=5.0, gt=0)
    db_connect_timeout_seconds: float = Field(default=5.0, gt=0)

    # Worker: how often an idle worker checks for queued runs, the cap on retry
    # backoff when polling fails (e.g. database down), and how long in-flight
    # work may continue after SIGTERM before it is cancelled.
    worker_poll_interval_seconds: float = Field(default=1.0, gt=0)
    worker_max_backoff_seconds: float = Field(default=30.0, gt=0)
    worker_shutdown_grace_seconds: float = Field(default=25.0, gt=0)

    # Run execution (TDD §7, ADR-009, ADR-014).
    # How many runs one worker process executes at once.
    worker_concurrency: int = Field(default=4, ge=1, le=64)
    # A claim expires this long after the last heartbeat (sent every lease/3).
    # Shorter recovers crashed work sooner; longer tolerates a slow database.
    run_lease_seconds: float = Field(default=30.0, ge=3)
    # Hard limit on one run, provider wait included. Not retried after submission.
    run_timeout_seconds: float = Field(default=120.0, gt=0)
    # Streamed text is saved in batches: whichever comes first (ADR-009).
    delta_flush_interval_seconds: float = Field(default=0.1, gt=0, le=5)
    delta_flush_max_chars: int = Field(default=2048, ge=1)
    # A run requeued this many times without ever reaching the provider fails.
    run_max_attempts: int = Field(default=3, ge=1, le=10)

    # Live event stream (SSE, ADR-009).
    # Fallback re-read when no NOTIFY arrives (e.g. listener reconnecting).
    sse_poll_interval_seconds: float = Field(default=2.0, gt=0, le=60)
    # Comment line sent when idle, so proxies don't close a quiet stream.
    sse_heartbeat_seconds: float = Field(default=15.0, gt=0, le=120)
    # Streams end after this; the client reconnects with Last-Event-ID.
    # Bounds how long one request (and its auth check) can live.
    sse_max_duration_seconds: float = Field(default=1800.0, gt=0)

    # Provider-key encryption (ADR-006, TDD §9). "local": master keys from
    # CREDENTIAL_MASTER_KEYS, development/test only. Production needs a managed
    # KMS, which is deferred with hosting (ADR-008), so production refuses local.
    credential_key_provider: Literal["local"] = "local"
    # "1:<base64 32 bytes>,2:<base64 32 bytes>". Several versions allow rotation:
    # new keys are wrapped with the active one; older ones still decrypt.
    credential_master_keys: SecretStr | None = None
    # Defaults to the highest configured version.
    credential_active_key_version: int | None = Field(default=None, ge=1)

    # Provider keys (FR-02, TDD §9). A key check is one read-only provider call.
    provider_key_check_timeout_seconds: float = Field(default=10.0, gt=0, le=60)
    # Abuse limit on PUT .../connection, per user (each attempt calls a provider).
    provider_key_saves_per_minute: int = Field(default=10, ge=1, le=600)

    @field_validator("cors_allowed_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        # Accept the human-friendly "a,b" form used in .env files.
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value

    @field_validator("database_url")
    @classmethod
    def _require_async_driver(cls, value: SecretStr) -> SecretStr:
        # The whole backend is async; a sync driver URL would block the event loop.
        if not value.get_secret_value().startswith("postgresql+asyncpg://"):
            raise ValueError("DATABASE_URL must use the postgresql+asyncpg:// scheme")
        return value

    @field_validator("credential_master_keys")
    @classmethod
    def _check_master_keys(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and value.get_secret_value().strip():
            _parse_master_keys(value.get_secret_value())  # raises on bad format
            return value
        return None

    @model_validator(mode="after")
    def _check_active_key_version(self) -> Self:
        if self.credential_active_key_version is not None:
            if self.credential_active_key_version not in self.credential_master_keys_by_version():
                raise ValueError(
                    "CREDENTIAL_ACTIVE_KEY_VERSION must name a version in CREDENTIAL_MASTER_KEYS"
                )
        return self

    def credential_master_keys_by_version(self) -> dict[int, bytes]:
        """Decoded master keys. Call only where the key provider is built."""
        if self.credential_master_keys is None:
            return {}
        return _parse_master_keys(self.credential_master_keys.get_secret_value())

    @field_validator("supabase_url")
    @classmethod
    def _check_supabase_url(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        parsed = urlsplit(value.strip())
        local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        if parsed.scheme != "https" and not (parsed.scheme == "http" and local):
            raise ValueError("SUPABASE_URL must use https (http only for localhost)")
        if not parsed.hostname or parsed.query or parsed.fragment or parsed.path not in {"", "/"}:
            raise ValueError("SUPABASE_URL must be the project URL, e.g. https://<ref>.supabase.co")
        return value.strip().rstrip("/")

    @model_validator(mode="after")
    def _supabase_needs_url(self) -> Self:
        if self.auth_mode is AuthMode.SUPABASE and self.supabase_url is None:
            raise ValueError("AUTH_MODE=supabase requires SUPABASE_URL")
        return self

    @model_validator(mode="after")
    def _production_guard(self) -> Self:
        """Fail closed: dev-only features can never run in production (ADR-012)."""
        if self.app_env is AppEnv.PRODUCTION:
            if self.auth_mode is AuthMode.DEV:
                raise ValueError("AUTH_MODE=dev is not allowed when APP_ENV=production")
            if self.mock_provider_enabled:
                raise ValueError("MOCK_PROVIDER_ENABLED is not allowed when APP_ENV=production")
            if "*" in self.cors_allowed_origins:
                raise ValueError("Wildcard CORS origin is not allowed in production")
            if self.credential_key_provider == "local":
                raise ValueError(
                    "CREDENTIAL_KEY_PROVIDER=local is not allowed when APP_ENV=production "
                    "(production master keys belong in a managed KMS, ADR-006)"
                )
        return self

    @property
    def is_production(self) -> bool:
        return self.app_env is AppEnv.PRODUCTION


def _parse_master_keys(raw: str) -> dict[int, bytes]:
    """Parse "1:<base64>,2:<base64>". Errors never include key material."""
    keys: dict[int, bytes] = {}
    for position, entry in enumerate(part.strip() for part in raw.split(",") if part.strip()):
        version_text, sep, encoded = entry.partition(":")
        if not sep or not version_text.strip().isdigit() or int(version_text) < 1:
            raise ValueError(
                f"CREDENTIAL_MASTER_KEYS entry {position + 1} must look like <version>:<base64 key>"
            )
        version = int(version_text)
        if version in keys:
            raise ValueError(f"CREDENTIAL_MASTER_KEYS has version {version} more than once")
        try:
            key = base64.b64decode(encoded.strip(), validate=True)
        except (binascii.Error, ValueError):
            raise ValueError(
                f"CREDENTIAL_MASTER_KEYS version {version} is not valid base64"
            ) from None
        if len(key) != 32:
            raise ValueError(f"CREDENTIAL_MASTER_KEYS version {version} must decode to 32 bytes")
        keys[version] = key
    if not keys:
        raise ValueError("CREDENTIAL_MASTER_KEYS is set but contains no keys")
    return keys


@lru_cache
def get_settings() -> Settings:
    """Process-wide settings, read from the environment once.

    ENV_FILE overrides which dotenv file is read; set it to "" to read real
    environment variables only (used by process-level tests for isolation).
    """
    env_file = os.environ.get("ENV_FILE", str(_REPO_ROOT_ENV_FILE)) or None
    return Settings(_env_file=env_file)  # values come from the environment
