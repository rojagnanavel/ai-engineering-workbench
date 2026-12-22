"""Envelope encryption of provider keys (FR-03, ADR-006, TDD §9)."""

import base64
import dataclasses
import logging
import os
import uuid

import pytest
from pydantic import SecretStr, ValidationError

from app.domain.providers import Provider
from app.domain.providers.credentials import (
    CredentialContext,
    CredentialDecryptionError,
    EncryptedCredential,
)
from app.generate_credential_key import main as generate_key
from app.infrastructure.crypto import EnvelopeCipher, LocalKeyProvider, build_credential_cipher
from app.infrastructure.crypto.factory import CredentialKeysNotConfiguredError
from tests.conftest import make_settings

API_KEY = SecretStr("sk-test-" + "x" * 40 + "-canary-7f3a")
ALICE = CredentialContext(uuid.UUID(int=1), Provider.OPENAI)
BOB = CredentialContext(uuid.UUID(int=2), Provider.OPENAI)

K1, K2 = os.urandom(32), os.urandom(32)


def cipher(keys: dict[int, bytes] | None = None, active: int = 1) -> EnvelopeCipher:
    return EnvelopeCipher(LocalKeyProvider(keys or {1: K1}, active))


def flip_last_byte(data: bytes) -> bytes:
    return data[:-1] + bytes([data[-1] ^ 0x01])


async def test_round_trip_returns_the_same_key() -> None:
    c = cipher()
    stored = await c.encrypt(API_KEY, ALICE)
    assert (await c.decrypt(stored, ALICE)).get_secret_value() == API_KEY.get_secret_value()


async def test_stored_form_reveals_nothing_about_the_key() -> None:
    stored = await cipher().encrypt(API_KEY, ALICE)
    secret = API_KEY.get_secret_value().encode()
    for blob in (stored.ciphertext, stored.nonce, stored.wrapped_data_key):
        assert secret not in blob and b"canary" not in blob
    # repr() (and so logs and tracebacks) shows no stored bytes at all.
    assert "ciphertext=" not in repr(stored) and "key_version=1" in repr(stored)


async def test_each_encryption_uses_fresh_randomness() -> None:
    c = cipher()
    first, second = await c.encrypt(API_KEY, ALICE), await c.encrypt(API_KEY, ALICE)
    assert first.nonce != second.nonce
    assert first.ciphertext != second.ciphertext
    assert first.wrapped_data_key != second.wrapped_data_key  # a new data key each time


@pytest.mark.parametrize("field", ["ciphertext", "nonce", "wrapped_data_key"])
async def test_any_tampering_is_detected(field: str) -> None:
    c = cipher()
    stored = await c.encrypt(API_KEY, ALICE)
    changes: dict[str, bytes] = {field: flip_last_byte(getattr(stored, field))}
    tampered = dataclasses.replace(stored, **changes)  # type: ignore[arg-type]
    with pytest.raises(CredentialDecryptionError):
        await c.decrypt(tampered, ALICE)


@pytest.mark.parametrize(
    "other",
    [BOB, CredentialContext(ALICE.user_id, Provider.ANTHROPIC)],
    ids=["another user", "another provider"],
)
async def test_a_key_moved_to_another_owner_or_provider_does_not_decrypt(
    other: CredentialContext,
) -> None:
    c = cipher()
    stored = await c.encrypt(API_KEY, ALICE)
    with pytest.raises(CredentialDecryptionError):
        await c.decrypt(stored, other)


async def test_errors_carry_no_detail() -> None:
    c = cipher()
    stored = await c.encrypt(API_KEY, ALICE)
    with pytest.raises(CredentialDecryptionError) as caught:
        await c.decrypt(stored, BOB)
    assert str(caught.value) == "stored credential could not be decrypted"
    assert caught.value.__cause__ is None and caught.value.__suppress_context__


async def test_a_wrapped_data_key_is_bound_to_its_owner() -> None:
    keys = LocalKeyProvider({1: K1}, 1)
    version, wrapped = await keys.wrap(os.urandom(32), ALICE.associated_data())
    with pytest.raises(CredentialDecryptionError):
        await keys.unwrap(version, wrapped, BOB.associated_data())


async def test_a_wrapped_data_key_cannot_be_relabelled_as_another_version() -> None:
    # Even if two versions held the same bytes, the version is authenticated.
    keys = LocalKeyProvider({1: K1, 2: K1}, 1)
    _, wrapped = await keys.wrap(os.urandom(32), ALICE.associated_data())
    with pytest.raises(CredentialDecryptionError):
        await keys.unwrap(2, wrapped, ALICE.associated_data())


async def test_unknown_master_key_version_fails_cleanly() -> None:
    stored = await cipher({2: K2}, active=2).encrypt(API_KEY, ALICE)
    with pytest.raises(CredentialDecryptionError):
        await cipher({1: K1}).decrypt(stored, ALICE)


class TestRotation:
    async def test_new_keys_use_the_active_version_and_old_ones_still_decrypt(self) -> None:
        old = await cipher({1: K1}).encrypt(API_KEY, ALICE)
        rotated = cipher({1: K1, 2: K2}, active=2)
        assert (await rotated.encrypt(API_KEY, ALICE)).key_version == 2
        assert (await rotated.decrypt(old, ALICE)).get_secret_value() == API_KEY.get_secret_value()

    async def test_rewrap_moves_a_key_to_the_active_version_without_touching_the_ciphertext(
        self,
    ) -> None:
        old = await cipher({1: K1}).encrypt(API_KEY, ALICE)
        rewrapped = await cipher({1: K1, 2: K2}, active=2).rewrap(old, ALICE)
        assert rewrapped.key_version == 2
        assert (rewrapped.ciphertext, rewrapped.nonce) == (old.ciphertext, old.nonce)
        # Once rewrapped, master key 1 can be retired.
        retired = cipher({2: K2}, active=2)
        assert (await retired.decrypt(rewrapped, ALICE)).get_secret_value() == (
            API_KEY.get_secret_value()
        )

    async def test_rewrap_is_a_no_op_for_the_active_version(self) -> None:
        c = cipher({1: K1, 2: K2}, active=2)
        current = await c.encrypt(API_KEY, ALICE)
        assert await c.rewrap(current, ALICE) is current


class TestLocalKeyProvider:
    def test_rejects_wrong_key_length(self) -> None:
        with pytest.raises(ValueError, match="32 bytes"):
            LocalKeyProvider({1: os.urandom(16)}, 1)

    def test_rejects_an_active_version_that_is_not_configured(self) -> None:
        with pytest.raises(ValueError, match="version 2"):
            LocalKeyProvider({1: K1}, 2)

    def test_repr_hides_key_material(self) -> None:
        text = repr(LocalKeyProvider({1: K1, 2: K2}, 2))
        assert text == "LocalKeyProvider(versions=[1, 2], active=2)"


def key_entry(version: int, key: bytes) -> str:
    return f"{version}:{base64.b64encode(key).decode()}"


class TestSettings:
    def test_parses_versioned_keys_and_defaults_to_the_highest(self) -> None:
        settings = make_settings(credential_master_keys=f"{key_entry(1, K1)}, {key_entry(2, K2)}")
        assert settings.credential_master_keys_by_version() == {1: K1, 2: K2}
        assert "LocalKeyProvider" in repr(build_credential_cipher(settings)._keys)
        assert build_credential_cipher(settings)._keys.active_version == 2

    def test_explicit_active_version_is_honoured(self) -> None:
        settings = make_settings(
            credential_master_keys=f"{key_entry(1, K1)},{key_entry(2, K2)}",
            credential_active_key_version=1,
        )
        assert build_credential_cipher(settings)._keys.active_version == 1

    @pytest.mark.parametrize(
        ("raw", "message"),
        [
            ("not-a-key", "must look like"),
            ("0:" + base64.b64encode(K1).decode(), "must look like"),
            ("1:%%%", "not valid base64"),
            ("1:" + base64.b64encode(b"short").decode(), "32 bytes"),
            (f"{key_entry(1, K1)},{key_entry(1, K2)}", "more than once"),
        ],
    )
    def test_rejects_malformed_keys_without_echoing_them(self, raw: str, message: str) -> None:
        with pytest.raises(ValidationError, match=message) as caught:
            make_settings(credential_master_keys=raw)
        assert base64.b64encode(K1).decode() not in str(caught.value)
        assert base64.b64encode(K2).decode() not in str(caught.value)

    def test_active_version_must_exist(self) -> None:
        with pytest.raises(ValidationError, match="must name a version"):
            make_settings(credential_master_keys=key_entry(1, K1), credential_active_key_version=3)

    def test_blank_means_not_configured(self) -> None:
        settings = make_settings(credential_master_keys="  ")
        assert settings.credential_master_keys is None
        with pytest.raises(CredentialKeysNotConfiguredError, match="generate_credential_key"):
            build_credential_cipher(settings)

    def test_master_keys_never_appear_in_settings_repr(self) -> None:
        settings = make_settings(credential_master_keys=key_entry(1, K1))
        assert base64.b64encode(K1).decode() not in repr(settings)

    def test_production_refuses_local_master_keys(self) -> None:
        with pytest.raises(ValidationError, match="CREDENTIAL_KEY_PROVIDER=local"):
            make_settings(
                app_env="production",
                auth_mode="supabase",
                supabase_url="https://example.supabase.co",
                credential_master_keys=key_entry(1, K1),
            )


def test_key_generator_prints_a_usable_entry(capsys: pytest.CaptureFixture[str]) -> None:
    assert generate_key(["2"]) == 0
    entry = capsys.readouterr().out.strip()
    settings = make_settings(credential_master_keys=entry)
    assert list(settings.credential_master_keys_by_version()) == [2]
    assert len(settings.credential_master_keys_by_version()[2]) == 32


async def test_encryption_logs_nothing(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    c = cipher()
    await c.decrypt(await c.encrypt(API_KEY, ALICE), ALICE)
    assert "canary" not in caplog.text


def test_encrypted_credential_is_immutable() -> None:
    stored = EncryptedCredential(b"c", b"n", b"w", 1)
    with pytest.raises(dataclasses.FrozenInstanceError):
        stored.key_version = 2  # type: ignore[misc]


class ContextBlindKeys:
    """A key provider that ignores associated data, like a KMS without encryption context."""

    active_version = 1

    async def wrap(self, data_key: bytes, associated_data: bytes) -> tuple[int, bytes]:
        return 1, data_key  # no protection at all: isolates the inner layer

    async def unwrap(self, version: int, wrapped: bytes, associated_data: bytes) -> bytes:
        return wrapped


async def test_the_api_key_layer_binds_the_owner_on_its_own() -> None:
    # Defence in depth: even if the master-key layer checked nothing, the
    # encrypted API key itself refuses to decrypt for another owner.
    c = EnvelopeCipher(ContextBlindKeys())
    stored = await c.encrypt(API_KEY, ALICE)
    assert (await c.decrypt(stored, ALICE)).get_secret_value() == API_KEY.get_secret_value()
    with pytest.raises(CredentialDecryptionError):
        await c.decrypt(stored, BOB)
