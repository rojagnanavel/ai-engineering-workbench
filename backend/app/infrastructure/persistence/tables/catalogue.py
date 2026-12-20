import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.domain.catalogue import ModelLifecycleStatus
from app.domain.providers import Provider
from app.infrastructure.persistence.base import Base
from app.infrastructure.persistence.columns import created_at, enum_check, updated_at, uuid_pk


class ModelRow(Base):
    """A curated catalogue entry (TDD §3).

    Identity is split three ways, so none of them has to double as another:
      id                -> stable internal key, referenced by runs forever
      provider_model_id -> exactly what the provider API expects
      display_name      -> what users see; free to change
    Pricing lives in model_pricing_versions (Milestone 6), effective-dated.
    """

    __tablename__ = "models"
    __table_args__ = (
        UniqueConstraint("provider", "provider_model_id", name="uq_models_provider_model_id"),
        enum_check("provider", Provider, "provider_valid"),
        enum_check("status", ModelLifecycleStatus, "status_valid"),
        CheckConstraint(
            "context_window IS NULL OR context_window > 0", name="context_window_positive"
        ),
        CheckConstraint(
            "max_output_tokens IS NULL OR max_output_tokens > 0", name="max_output_tokens_positive"
        ),
        # The selection UI lists selectable models per provider (TDD §5 catalogue index).
        Index("ix_models_provider_status", "provider", "status"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    provider_model_id: Mapped[str] = mapped_column(String(255), nullable=False)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    # NULL means "unknown", not "unlimited": validation treats unknown conservatively (TDD §2).
    context_window: Mapped[int | None] = mapped_column(Integer)
    max_output_tokens: Mapped[int | None] = mapped_column(Integer)
    # Parameter support and operational features vary by model, and their shape will
    # evolve, so they're kept as JSONB validated by a Pydantic schema in step 2.2.
    # Typed columns are kept for anything we filter or sort by.
    capabilities: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    capabilities_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at()
    updated_at: Mapped[datetime] = updated_at()
