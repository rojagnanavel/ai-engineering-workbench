"""Provider identity and connection state, shared by the catalogue and connections."""

from enum import StrEnum


class Provider(StrEnum):
    """Controlled provider values (TDD §3).

    MOCK is the deterministic test/development provider (ADR-012). It is a
    real enum member so the whole pipeline (catalogue, validation, execution)
    exercises the same code paths as real providers. Seeding and settings keep
    it out of production.
    """

    OPENAI = "openai"
    ANTHROPIC = "anthropic"
    GOOGLE = "google"
    MOCK = "mock"


class ConnectionStatus(StrEnum):
    """State of a user's stored provider key.

    There is no "unvalidated" state: a key is stored only after it validates
    (FR-02). It becomes INVALID if a provider later rejects it, for example
    when the user revokes the key at the provider.
    """

    ACTIVE = "active"
    INVALID = "invalid"


class CredentialAuditAction(StrEnum):
    """What happened to a stored key (TDD §9: key changes are audited)."""

    CONNECTED = "connected"  # first key for this provider, validated and stored
    REPLACED = "replaced"  # a new key validated and replaced the old one
    VALIDATION_FAILED = "validation_failed"  # rejected; any existing key was kept
    DISCONNECTED = "disconnected"  # the user deleted the connection and its key


def requires_connection(provider: Provider) -> bool:
    """Whether running this provider's models needs the user's own API key.

    The mock provider runs without one (ADR-012); every real provider needs one.
    """
    return provider is not Provider.MOCK


_DISPLAY_NAMES = {
    Provider.OPENAI: "OpenAI",
    Provider.ANTHROPIC: "Anthropic",
    Provider.GOOGLE: "Google",
    Provider.MOCK: "Mock (development)",
}


def display_name(provider: Provider) -> str:
    return _DISPLAY_NAMES[provider]
