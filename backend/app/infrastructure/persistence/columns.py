"""Column helpers shared by every table, so conventions are applied once."""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint, DateTime, Uuid, func, text
from sqlalchemy.orm import Mapped, mapped_column


def uuid_pk() -> Mapped[uuid.UUID]:
    # UUIDv7 (built into PostgreSQL 18) is time-ordered: new rows land at the end
    # of the primary-key index instead of at random positions, as UUIDv4 would.
    # That keeps index pages dense and inserts cheap as tables grow, while IDs
    # stay unguessable enough for URLs. Generated in the database, so rows
    # inserted outside the ORM (seeds, psql) get IDs too.
    return mapped_column(Uuid, primary_key=True, server_default=text("uuidv7()"))


def created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


def updated_at() -> Mapped[datetime]:
    return mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


def enum_check(column: str, enum: type[StrEnum], name: str) -> CheckConstraint:
    """Restrict a text column to an enum's values.

    Text + CHECK instead of a native PostgreSQL ENUM type: adding a value later
    is a plain constraint swap in a migration, while ALTER TYPE ... ADD VALUE has
    transaction restrictions and values can never be removed.
    """
    values = ", ".join(f"'{member.value}'" for member in enum)
    return CheckConstraint(f"{column} IN ({values})", name=name)
