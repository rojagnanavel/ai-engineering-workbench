import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, String
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.persistence.base import Base
from app.infrastructure.persistence.columns import created_at, updated_at, uuid_pk


class UserRow(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("length(auth_subject) BETWEEN 1 AND 255", name="auth_subject_length"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    # The identity provider's stable subject (JWT `sub`). Unique: one local user per identity.
    auth_subject: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    created_at: Mapped[datetime] = created_at()
    updated_at: Mapped[datetime] = updated_at()
