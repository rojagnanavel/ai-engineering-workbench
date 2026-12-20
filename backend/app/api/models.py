"""GET /api/v1/models: the curated catalogue, as the model picker needs it (FR-04)."""

import uuid

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.api.deps import CurrentPrincipal, DbSession
from app.core.config import Settings
from app.domain.catalogue import ModelCapabilities, ModelLifecycleStatus
from app.domain.providers import Provider
from app.infrastructure.persistence.repositories.models import SqlModelCatalogue

router = APIRouter(prefix="/api/v1/models", tags=["models"])


class ModelOut(BaseModel):
    id: uuid.UUID
    provider: Provider
    provider_model_id: str
    display_name: str
    description: str | None
    status: ModelLifecycleStatus
    context_window: int | None
    max_output_tokens: int | None
    capabilities: ModelCapabilities


class ModelList(BaseModel):
    # A wrapping object rather than a bare JSON array: fields like pagination
    # or a catalogue version can be added later without breaking clients.
    items: list[ModelOut]


@router.get("", response_model=ModelList, response_model_exclude_none=False)
async def list_models(
    request: Request,
    session: DbSession,
    # Requires sign-in, but not a user row: listing the catalogue writes nothing.
    _principal: CurrentPrincipal,
) -> ModelList:
    settings: Settings = request.app.state.settings
    # Mock models are filtered here as well as at seed time. Defence in depth: a
    # database seeded in development and then pointed at by a production-like
    # config still never shows them.
    models = await SqlModelCatalogue(session).list_selectable(
        include_mock=settings.mock_provider_enabled
    )
    return ModelList(
        items=[
            ModelOut(
                id=m.id,
                provider=m.provider,
                provider_model_id=m.provider_model_id,
                display_name=m.display_name,
                description=m.description,
                status=m.status,
                context_window=m.context_window,
                max_output_tokens=m.max_output_tokens,
                capabilities=m.capabilities,
            )
            for m in models
        ]
    )
