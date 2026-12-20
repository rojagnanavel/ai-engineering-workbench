import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.domain.providers import ConnectionStatus, Provider
from app.infrastructure.persistence.base import Base
from app.infrastructure.persistence.columns import created_at, enum_check, updated_at, uuid_pk


class ProviderConnectionRow(Base):
    """A user's connection to one provider: metadata only in step 2.1.

    The encrypted key material (ciphertext, nonce, wrapped data key, key
    version: ADR-006) is added by its own migration in Milestone 4, together
    with the code that writes it. Adding columns that nothing reads yet would
    let their design drift from the encryption code.
    """

    __tablename__ = "provider_connections"
    __table_args__ = (
        # FR-02 / TDD §4: one active key per provider per user, enforced by the database.
        UniqueConstraint("user_id", "provider", name="uq_provider_connections_user_provider"),
        enum_check("provider", Provider, "provider_valid"),
        enum_check("status", ConnectionStatus, "status_valid"),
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
    validated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = created_at()
    updated_at: Mapped[datetime] = updated_at()
