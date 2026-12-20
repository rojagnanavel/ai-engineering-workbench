"""Synchronise the catalogue file into the `models` table (ADR-012).

Idempotent: running it twice changes nothing the second time. That makes it
safe to run on every deploy (the compose `migrate` service runs it after
migrations), so the database never drifts from the reviewed file.
"""

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.domain.providers import Provider
from app.infrastructure.catalogue.file import CatalogueEntry, CatalogueError, CatalogueFile
from app.infrastructure.persistence.tables import ModelRow

# Arbitrary constant naming "the catalogue seed" for a PostgreSQL advisory lock.
_SEED_LOCK_ID = 7_202_612_201


@dataclass
class SeedReport:
    inserted: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)  # not for this environment


def _included(entry: CatalogueEntry, settings: Settings) -> bool:
    if settings.app_env not in entry.environments:
        return False
    return entry.provider is not Provider.MOCK or settings.mock_provider_enabled


def _as_utc_midnight(day: date | None) -> datetime | None:
    # The file records a review *date*; the column is a timestamp, stored at UTC midnight.
    return datetime.combine(day, time(), tzinfo=UTC) if day else None


def _values(entry: CatalogueEntry) -> dict[str, Any]:
    return {
        "display_name": entry.display_name,
        "description": entry.description,
        "status": entry.status.value,
        "context_window": entry.context_window,
        "max_output_tokens": entry.max_output_tokens,
        "capabilities": entry.capabilities.model_dump(mode="json", exclude_none=True),
        "capabilities_verified_at": _as_utc_midnight(entry.capabilities_verified_at),
    }


def _current(row: ModelRow) -> dict[str, Any]:
    verified = row.capabilities_verified_at
    return {
        "display_name": row.display_name,
        "description": row.description,
        "status": row.status,
        "context_window": row.context_window,
        "max_output_tokens": row.max_output_tokens,
        "capabilities": row.capabilities,
        "capabilities_verified_at": verified.astimezone(UTC) if verified else None,
    }


async def sync_catalogue(
    session: AsyncSession, catalogue: CatalogueFile, settings: Settings
) -> SeedReport:
    """Apply the catalogue in the caller's transaction. The caller commits."""
    # Two deploys starting at once would both run the seed. A transaction-scoped
    # advisory lock makes the second wait for the first, then find nothing to do,
    # instead of both inserting and one failing on the unique constraint.
    await session.execute(text("SELECT pg_advisory_xact_lock(:id)"), {"id": _SEED_LOCK_ID})

    rows = {
        (row.provider, row.provider_model_id): row
        for row in await session.scalars(select(ModelRow))
    }
    in_file = {(entry.provider.value, entry.provider_model_id) for entry in catalogue.models}
    missing = sorted(f"{p}/{m}" for p, m in rows.keys() - in_file)
    if missing:
        # Runs reference models forever; deleting one from the file would orphan
        # that history. Retiring keeps it readable but unselectable.
        raise CatalogueError(
            "models in the database are missing from the catalogue file: "
            + ", ".join(missing)
            + ". Set `status: retired` instead of deleting an entry."
        )

    report = SeedReport()
    for entry in catalogue.models:
        name = f"{entry.provider}/{entry.provider_model_id}"
        if not _included(entry, settings):
            report.skipped.append(name)
            continue
        values = _values(entry)
        row = rows.get((entry.provider.value, entry.provider_model_id))
        if row is None:
            session.add(
                ModelRow(
                    provider=entry.provider.value,
                    provider_model_id=entry.provider_model_id,
                    **values,
                )
            )
            report.inserted.append(name)
        elif _current(row) != values:
            for key, value in values.items():
                setattr(row, key, value)
            report.updated.append(name)
        else:
            report.unchanged.append(name)
    await session.flush()
    return report
