"""POST /api/v1/experiments: save an experiment and, with run=true, start it (ADR-010)."""

import hashlib
import json
import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Header, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.api.deps import CurrentUser, DbSession
from app.application.start_experiment import (
    IdempotencyConflictError,
    IdempotencyKeyRequiredError,
    Limits,
    RequestedModel,
    SelectionInvalidError,
    StartExperiment,
    TooManyActiveExecutionsError,
    start_experiment,
)
from app.core.config import Settings
from app.core.errors import (
    AppError,
    BadRequestError,
    ConflictError,
    NotFoundError,
    TooManyRequestsError,
    UnprocessableError,
)
from app.core.rate_limit import SlidingWindowLimiter
from app.domain.catalogue import CatalogueModel
from app.domain.experiments import ExecutionStatus, ModelRunStatus
from app.domain.generation import GenerationSettings
from app.infrastructure.persistence.repositories.execution_reads import (
    ExecutionListItem,
    SqlExecutionReader,
)
from app.infrastructure.persistence.repositories.executions import SqlExecutionStore
from app.infrastructure.persistence.repositories.experiments import SqlExperimentRepository
from app.infrastructure.persistence.repositories.models import SqlModelCatalogue
from app.infrastructure.persistence.repositories.provider_connections import (
    SqlProviderConnectionRepository,
)
from app.infrastructure.provider_adapters.registry import AdapterRegistry

router = APIRouter(prefix="/api/v1/experiments", tags=["experiments"])


class IdempotencyKeyReusedError(ConflictError):
    code = "idempotency_key_reused"
    message = "This Idempotency-Key was already used for a different request."


class TooManyActiveError(AppError):
    status_code = 429
    code = "too_many_active_executions"


IdempotencyKey = Annotated[
    str | None,
    Header(
        alias="Idempotency-Key",
        min_length=1,
        max_length=255,
        pattern=r"^[\x21-\x7E]+$",  # visible ASCII, no spaces
        description="Required when run=true. Reuse it when retrying the same request.",
    ),
]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")  # unknown fields are errors, not ignored


class SettingsIn(_In):
    temperature: float | None = None
    top_p: float | None = None
    max_output_tokens: StrictInt | None = None


class ModelIn(_In):
    model_id: uuid.UUID
    settings: SettingsIn = Field(default_factory=SettingsIn)


class CreateExperimentIn(_In):
    name: str | None = Field(default=None, max_length=200)
    prompt: str
    system_prompt: str | None = None
    # A generous structural bound; the configured limit is enforced by the use case
    # so its error has the same shape as every other selection problem.
    models: list[ModelIn] = Field(min_length=1, max_length=50)
    run: bool = True


class RunOut(BaseModel):
    id: uuid.UUID
    model_id: uuid.UUID
    position: int
    status: ModelRunStatus


class ExecutionOut(BaseModel):
    id: uuid.UUID
    status: ExecutionStatus
    runs: list[RunOut]


class ExperimentRef(BaseModel):
    id: uuid.UUID
    name: str


class IssueOut(BaseModel):
    model_id: str | None
    code: str
    field: str | None
    message: str


class CreateExperimentOut(BaseModel):
    experiment: ExperimentRef
    execution: ExecutionOut | None
    warnings: list[IssueOut]


def fingerprint(body: CreateExperimentIn) -> str:
    """SHA-256 of the request's *meaning*: key order and whitespace don't matter."""
    canonical = json.dumps(body.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=CreateExperimentOut,
    responses={400: {}, 409: {}, 413: {}, 422: {}, 429: {}},
)
async def create_experiment(
    body: CreateExperimentIn,
    request: Request,
    response: Response,
    user: CurrentUser,
    session: DbSession,
    idempotency_key: IdempotencyKey = None,
) -> CreateExperimentOut:
    limiter: SlidingWindowLimiter = request.app.state.experiment_limiter
    if (wait := limiter.check(user.id)) is not None:
        raise TooManyRequestsError(wait)
    settings: Settings = request.app.state.settings
    adapters: AdapterRegistry = request.app.state.adapters
    command = StartExperiment(
        name=body.name,
        prompt=body.prompt,
        system_prompt=body.system_prompt,
        models=[
            RequestedModel(
                m.model_id,
                GenerationSettings(
                    temperature=m.settings.temperature,
                    top_p=m.settings.top_p,
                    max_output_tokens=m.settings.max_output_tokens,
                ),
            )
            for m in body.models
        ],
        run=body.run,
        idempotency_key=idempotency_key,
        request_fingerprint=fingerprint(body),
    )
    try:
        result = await start_experiment(
            command,
            experiments=SqlExperimentRepository(session, user.id),
            executions=SqlExecutionStore(session, user.id),
            catalogue=_Catalogue(SqlModelCatalogue(session), settings.mock_provider_enabled),
            transaction=session,
            available_providers=adapters.providers,
            limits=Limits(
                settings.max_models_per_execution,
                settings.max_prompt_chars,
                settings.max_active_executions_per_user,
            ),
            connections={
                c.provider: c.status
                for c in await SqlProviderConnectionRepository(session, user.id).list()
            },
        )
    except IdempotencyKeyRequiredError:
        raise BadRequestError("An Idempotency-Key header is required when run is true.") from None
    except TooManyActiveExecutionsError as error:
        raise TooManyActiveError(
            f"You already have {error.limit} experiments running. Wait for one to finish."
        ) from None
    except IdempotencyConflictError:
        raise IdempotencyKeyReusedError() from None
    except SelectionInvalidError as invalid:
        raise UnprocessableError(
            "Some selected models or settings can't be used.",
            details=[issue.to_dict() for issue in invalid.issues],
        ) from None

    if result.execution:
        response.headers["Location"] = f"/api/v1/executions/{result.execution.id}"
    if result.replayed:
        # Same status and body as the first response, so a retrying client can't
        # tell the difference; the header says it was replayed.
        response.headers["Idempotent-Replayed"] = "true"
    execution = result.execution
    return CreateExperimentOut(
        experiment=ExperimentRef(id=result.experiment_id, name=result.experiment_name),
        execution=ExecutionOut(
            id=execution.id,
            status=execution.status,
            runs=[
                RunOut(id=r.id, model_id=r.model_id, position=r.position, status=r.status)
                for r in execution.runs
            ],
        )
        if execution
        else None,
        warnings=[IssueOut(**w.to_dict()) for w in result.warnings],
    )


class _Catalogue:
    """Adapts SqlModelCatalogue to the use case's port, hiding mocks when disabled."""

    def __init__(self, catalogue: SqlModelCatalogue, include_mock: bool) -> None:
        self._catalogue = catalogue
        self._include_mock = include_mock

    async def get_many(self, model_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, CatalogueModel]:
        return await self._catalogue.get_many(model_ids, include_mock=self._include_mock)


# --- reads ---------------------------------------------------------------------------


class ExecutionRefOut(BaseModel):
    id: uuid.UUID
    status: ExecutionStatus
    created_at: datetime
    completed_at: datetime | None


class ExperimentListItemOut(BaseModel):
    id: uuid.UUID
    name: str
    model_count: int
    created_at: datetime
    updated_at: datetime
    latest_execution: ExecutionRefOut | None


class ExperimentListOut(BaseModel):
    items: list[ExperimentListItemOut]


class ModelSelectionOut(BaseModel):
    model_id: uuid.UUID
    position: int
    settings: dict[str, object]


class ExperimentOut(BaseModel):
    id: uuid.UUID
    name: str
    prompt: str
    system_prompt: str | None
    # The latest effective configuration (ADR-011), what a rerun would use.
    models: list[ModelSelectionOut]
    created_at: datetime
    updated_at: datetime
    executions: list[ExecutionRefOut]  # newest first


def _ref(item: ExecutionListItem) -> ExecutionRefOut:
    return ExecutionRefOut(
        id=item.id, status=item.status, created_at=item.created_at, completed_at=item.completed_at
    )


@router.get("", response_model=ExperimentListOut)
async def list_experiments(
    user: CurrentUser,
    session: DbSession,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> ExperimentListOut:
    experiments = await SqlExperimentRepository(session, user.id).list_recent(limit)
    latest = await SqlExecutionReader(session, user.id).latest_by_experiment(
        [e.id for e in experiments]
    )
    return ExperimentListOut(
        items=[
            ExperimentListItemOut(
                id=e.id,
                name=e.name,
                model_count=len(e.models),
                created_at=e.created_at,
                updated_at=e.updated_at,
                latest_execution=_ref(latest[e.id]) if e.id in latest else None,
            )
            for e in experiments
        ]
    )


@router.get("/{experiment_id}", response_model=ExperimentOut, responses={404: {}})
async def get_experiment(
    experiment_id: uuid.UUID, user: CurrentUser, session: DbSession
) -> ExperimentOut:
    experiment = await SqlExperimentRepository(session, user.id).get(experiment_id)
    if experiment is None:
        raise NotFoundError("Experiment not found.")
    executions = await SqlExecutionReader(session, user.id).list_for_experiment(experiment.id)
    return ExperimentOut(
        id=experiment.id,
        name=experiment.name,
        prompt=experiment.prompt,
        system_prompt=experiment.system_prompt,
        models=[
            ModelSelectionOut(model_id=m.model_id, position=i, settings=dict(m.settings))
            for i, m in enumerate(experiment.models)
        ],
        created_at=experiment.created_at,
        updated_at=experiment.updated_at,
        executions=[_ref(item) for item in executions],
    )
