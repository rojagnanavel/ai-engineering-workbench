from app.core.config import Settings
from app.infrastructure.crypto.envelope import EnvelopeCipher
from app.infrastructure.crypto.local_keys import LocalKeyProvider


class CredentialKeysNotConfiguredError(RuntimeError):
    pass


def build_credential_cipher(settings: Settings) -> EnvelopeCipher:
    """The only place that chooses where master keys come from."""
    keys = settings.credential_master_keys_by_version()
    if not keys:
        raise CredentialKeysNotConfiguredError(
            "CREDENTIAL_MASTER_KEYS is not set. Generate one with: "
            "uv run python -m app.generate_credential_key"
        )
    active = settings.credential_active_key_version or max(keys)
    return EnvelopeCipher(LocalKeyProvider(keys, active))
