import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.domain.providers import ConnectionStatus, CredentialAuditAction, Provider
from app.infrastructure.persistence.base import Base
from app.infrastructure.persistence.columns import created_at, enum_check, updated_at, uuid_pk


class ProviderConnectionRow(Base):
    """A user's connection to one provider, with its key encrypted (ADR-006).

    There is no row without key material: a connection is created only after
    its key validates (FR-02), and disconnecting deletes the row, ciphertext
    included (TDD §9 "deleting a provider connection removes active ciphertext").
    """

    __tablename__ = "provider_connections"
    __table_args__ = (
        # FR-02 / TDD §4: one active key per provider per user, enforced by the database.
        UniqueConstraint("user_id", "provider", name="uq_provider_connections_user_provider"),
        enum_check("provider", Provider, "provider_valid"),
        enum_check("status", ConnectionStatus, "status_valid"),
        # Shape checks on the encrypted material: a bug that stores something
        # else (an empty value, a truncated blob) fails loudly at write time
        # instead of at the next decryption.
        CheckConstraint("octet_length(nonce) = 12", name="nonce_length"),
        # AES-GCM output is the encrypted key plus a 16-byte tag.
        CheckConstraint("octet_length(ciphertext) > 16", name="ciphertext_length"),
        CheckConstraint("octet_length(wrapped_data_key) > 0", name="wrapped_data_key_present"),
        CheckConstraint("key_version >= 1", name="key_version_positive"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    # CASCADE: deleting a user removes their connections. The unique constraint's
    # index starts with user_id, so it also serves this FK; no separate index needed.
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    # Masked display only (e.g. "…a1b2"), never enough to reconstruct the key (FR-03).
    key_hint: Mapped[str | None] = mapped_column(String(16))
    # EncryptedCredential (app.domain.providers.credentials). Never selected
    # except by the credential path; the repository's listing reads omit it.
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    nonce: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    wrapped_data_key: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    key_version: Mapped[int] = mapped_column(Integer, nullable=False)
    validated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = created_at()
    updated_at: Mapped[datetime] = updated_at()


class CredentialAuditEventRow(Base):
    """Append-only record of key changes (TDD §9: audited without the secret).

    No column can hold a key: the only free-form-looking values are the masked
    hint (16 chars at most) and an error code restricted to [a-z_].
    """

    __tablename__ = "credential_audit_events"
    __table_args__ = (
        enum_check("provider", Provider, "provider_valid"),
        enum_check("action", CredentialAuditAction, "action_valid"),
        CheckConstraint("error_code ~ '^[a-z_]{1,64}$'", name="error_code_format"),
        # A failed validation says why; successful actions have no error.
        CheckConstraint(
            "(action = 'validation_failed') = (error_code IS NOT NULL)",
            name="error_code_only_on_failure",
        ),
        # Owner history, newest first.
        Index("ix_credential_audit_events_user_id_occurred_at", "user_id", "occurred_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    # CASCADE: account deletion removes the user's audit trail too. Retention
    # policy is a release gate (TDD §9 "Deferred"), revisited then.
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    key_hint: Mapped[str | None] = mapped_column(String(16))
    error_code: Mapped[str | None] = mapped_column(String(64))
    # Correlates with logs for support, without logging anything sensitive.
    request_id: Mapped[str | None] = mapped_column(String(64))
    occurred_at: Mapped[datetime] = created_at()
