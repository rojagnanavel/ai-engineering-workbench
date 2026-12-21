import uuid
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.catalogue import CatalogueModel, ModelCapabilities, ModelLifecycleStatus
from app.domain.providers import Provider
from app.infrastructure.persistence.tables import ModelRow


def _to_domain(row: ModelRow) -> CatalogueModel:
    return CatalogueModel(
        id=row.id,
        provider=Provider(row.provider),
        provider_model_id=row.provider_model_id,
        display_name=row.display_name,
        description=row.description,
        status=ModelLifecycleStatus(row.status),
        context_window=row.context_window,
        max_output_tokens=row.max_output_tokens,
        # Re-validated on read: JSONB has no schema, so a hand-edited row fails
        # here, loudly, instead of reaching users or provider requests.
        capabilities=ModelCapabilities.model_validate(row.capabilities),
    )


class SqlModelCatalogue:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_selectable(self, *, include_mock: bool) -> list[CatalogueModel]:
        """Models a user may pick for a new execution: active and deprecated, never retired."""
        query = (
            select(ModelRow)
            .where(ModelRow.status != ModelLifecycleStatus.RETIRED.value)
            .order_by(ModelRow.provider, ModelRow.display_name)
        )
        if not include_mock:
            query = query.where(ModelRow.provider != Provider.MOCK.value)
        return [_to_domain(row) for row in await self._session.scalars(query)]

    async def get_many(
        self, model_ids: Sequence[uuid.UUID], *, include_mock: bool = True
    ) -> dict[uuid.UUID, CatalogueModel]:
        """Models by ID, including retired ones (so callers can say *why* one can't run)."""
        if not model_ids:
            return {}
        query = select(ModelRow).where(ModelRow.id.in_(list(model_ids)))
        if not include_mock:
            query = query.where(ModelRow.provider != Provider.MOCK.value)
        return {row.id: _to_domain(row) for row in await self._session.scalars(query)}
