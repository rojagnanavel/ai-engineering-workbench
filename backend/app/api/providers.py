"""Provider connections: /api/v1/providers (FR-02, FR-03, TDD §6).

Responses describe connections, never keys: no key, ciphertext or encryption
metadata is in any DTO here, and every response is `Cache-Control: no-store`.
"""

from datetime import UTC, datetime

from fastapi import APIRouter, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from app.api.deps import CurrentUser, DbSession
from app.application.provider_connections import (
    ConnectionDeps,
    InvalidProviderKeyError,
    KeyCheckFailedError,
    ProviderNotAvailableError,
    disconnect_provider,
    save_provider_key,
)
from app.core.context import current_request_id
from app.core.errors import (
    AppError,
    NotFoundError,
    ServiceUnavailableError,
    TooManyRequestsError,
    UnprocessableError,
)
from app.core.rate_limit import SlidingWindowLimiter
from app.domain.providers import ConnectionStatus, Provider
from app.domain.providers.connections import CredentialValidator, ProviderConnection
from app.domain.providers.credentials import CredentialCipher
from app.infrastructure.persistence.repositories.provider_connections import (
    SqlCredentialAuditLog,
    SqlProviderConnectionRepository,
)

router = APIRouter(prefix="/api/v1/providers", tags=["providers"])

DISPLAY_NAMES = {
    Provider.OPENAI: "OpenAI",
    Provider.ANTHROPIC: "Anthropic",
    Provider.GOOGLE: "Google",
    Provider.MOCK: "Mock (development)",
}


class ProviderNotFoundError(NotFoundError):
    code = "provider_not_available"
    message = "This provider isn't available in this deployment."


class ConnectionNotFoundError(NotFoundError):
    code = "not_connected"
    message = "No key is stored for this provider."


class ProviderKeyInvalidError(UnprocessableError):
    code = "provider_key_invalid"


class KeyCheckUnavailableError(AppError):
    status_code = 503
    code = "provider_key_check_failed"


class CredentialStorageNotConfiguredError(ServiceUnavailableError):
    code = "credential_storage_not_configured"
    message = "Provider keys can't be stored: CREDENTIAL_MASTER_KEYS is not configured."


class ConnectionOut(BaseModel):
    status: ConnectionStatus
    key_hint: str | None
    validated_at: datetime
    created_at: datetime
    updated_at: datetime

    @classmethod
    def of(cls, connection: ProviderConnection) -> "ConnectionOut":
        return cls(
            status=connection.status,
            key_hint=connection.key_hint,
            validated_at=connection.validated_at,
            created_at=connection.created_at,
            updated_at=connection.updated_at,
        )


class ProviderOut(BaseModel):
    provider: Provider
    display_name: str
    # Mock models run without a stored key (ADR-012); real providers need one.
    key_required: bool
    connection: ConnectionOut | None


class ProvidersOut(BaseModel):
    providers: list[ProviderOut]


class SaveKeyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # SecretStr: never in repr, logs or tracebacks. Validation errors never echo
    # it either (the 422 handler drops submitted values).
    api_key: SecretStr = Field(min_length=8, max_length=512)

    @field_validator("api_key")
    @classmethod
    def _no_whitespace(cls, value: SecretStr) -> SecretStr:
        # Pasted keys often carry a trailing newline: trim the ends. Spaces or
        # control characters inside are never part of a real key.
        trimmed = value.get_secret_value().strip()
        if not trimmed.isprintable() or any(char.isspace() for char in trimmed):
            raise ValueError("API key must not contain spaces or control characters")
        if len(trimmed) < 8:
            raise ValueError("API key is too short")
        return SecretStr(trimmed)


class SaveKeyOut(BaseModel):
    provider: Provider
    connection: ConnectionOut
    replaced: bool


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


def _validators(request: Request) -> dict[Provider, CredentialValidator]:
    validators: dict[Provider, CredentialValidator] = request.app.state.credential_validators
    return validators


def _provider(request: Request, name: str) -> Provider:
    # Unknown and unavailable providers look the same: 404, not 422.
    try:
        provider = Provider(name)
    except ValueError:
        raise ProviderNotFoundError() from None
    if provider not in _validators(request):
        raise ProviderNotFoundError()
    return provider


def _deps(session: DbSession, user: CurrentUser) -> ConnectionDeps:
    return ConnectionDeps(
        owner_id=user.id,
        connections=SqlProviderConnectionRepository(session, user.id),
        audit=SqlCredentialAuditLog(session, user.id),
        transaction=session,
        request_id=current_request_id(),
    )


@router.get("")
async def list_providers(
    request: Request, response: Response, user: CurrentUser, session: DbSession
) -> ProvidersOut:
    _no_store(response)
    connections = {
        c.provider: c for c in await SqlProviderConnectionRepository(session, user.id).list()
    }
    return ProvidersOut(
        providers=[
            ProviderOut(
                provider=provider,
                display_name=DISPLAY_NAMES[provider],
                key_required=provider is not Provider.MOCK,
                connection=(
                    ConnectionOut.of(connections[provider]) if provider in connections else None
                ),
            )
            for provider in sorted(_validators(request), key=lambda p: p is Provider.MOCK)
        ]
    )


@router.get("/{provider}/connection")
async def get_connection(
    provider: str, request: Request, response: Response, user: CurrentUser, session: DbSession
) -> ConnectionOut:
    _no_store(response)
    connection = await SqlProviderConnectionRepository(session, user.id).get(
        _provider(request, provider)
    )
    if connection is None:
        raise ConnectionNotFoundError()
    return ConnectionOut.of(connection)


@router.put(
    "/{provider}/connection",
    responses={
        200: {"description": "An existing key was replaced."},
        201: {"description": "The first key for this provider was stored."},
    },
)
async def save_key(
    provider: str,
    body: SaveKeyIn,
    request: Request,
    response: Response,
    user: CurrentUser,
    session: DbSession,
) -> SaveKeyOut:
    _no_store(response)
    chosen = _provider(request, provider)
    cipher: CredentialCipher | None = request.app.state.credential_cipher
    if cipher is None:
        raise CredentialStorageNotConfiguredError()
    limiter: SlidingWindowLimiter = request.app.state.provider_key_limiter
    if (wait := limiter.check(user.id)) is not None:
        raise TooManyRequestsError(wait)

    try:
        saved = await save_provider_key(
            chosen,
            body.api_key,
            _deps(session, user),
            validators=_validators(request),
            cipher=cipher,
            clock=lambda: datetime.now(UTC),
        )
    except ProviderNotAvailableError:
        raise ProviderNotFoundError() from None
    except InvalidProviderKeyError as exc:
        raise ProviderKeyInvalidError(exc.error.message) from None
    except KeyCheckFailedError as exc:
        error = KeyCheckUnavailableError(
            "The key couldn't be checked with the provider, so it wasn't saved. "
            + exc.error.message,
            details={"retryable": exc.error.retryable, "reason": exc.error.code.value},
        )
        if exc.error.retry_after_seconds:
            error.headers = {"Retry-After": str(int(exc.error.retry_after_seconds))}
        raise error from None

    response.status_code = status.HTTP_200_OK if saved.replaced else status.HTTP_201_CREATED
    return SaveKeyOut(
        provider=chosen, connection=ConnectionOut.of(saved.connection), replaced=saved.replaced
    )


@router.delete("/{provider}/connection", status_code=status.HTTP_204_NO_CONTENT)
async def delete_connection(
    provider: str, request: Request, user: CurrentUser, session: DbSession
) -> Response:
    if not await disconnect_provider(_provider(request, provider), _deps(session, user)):
        raise ConnectionNotFoundError()
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers={"Cache-Control": "no-store"})
