"""GET /api/v1/executions/{id}: an execution and every run's current result (FR-07, FR-08)."""

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel

from app.api.deps import CurrentUser, DbSession
from app.core.errors import NotFoundError
from app.domain.experiments import ExecutionStatus, ModelRunStatus
from app.infrastructure.persistence.repositories.execution_reads import (
    ExecutionView,
    SqlExecutionReader,
)

router = APIRouter(prefix="/api/v1/executions", tags=["executions"])


class RunModelOut(BaseModel):
    id: uuid.UUID
    display_name: str
    provider: str
    provider_model_id: str


class UsageOut(BaseModel):
    # null means "the provider didn't say", never zero (TDD §5).
    input_tokens: int | None
    output_tokens: int | None


class TimingOut(BaseModel):
    time_to_first_token_ms: int | None
    duration_ms: int | None
    started_at: datetime | None
    completed_at: datetime | None


class RunErrorOut(BaseModel):
    code: str
    category: str | None
    message: str
    retryable: bool | None
    retry_after_seconds: float | None
    provider_request_id: str | None


class RunOut(BaseModel):
    id: uuid.UUID
    position: int
    model: RunModelOut
    settings: dict[str, Any]
    status: ModelRunStatus
    output: str | None
    finish_reason: str | None
    usage: UsageOut
    timing: TimingOut
    error: RunErrorOut | None


class ExecutionOut(BaseModel):
    id: uuid.UUID
    experiment: dict[str, Any]
    source_execution_id: uuid.UUID | None
    status: ExecutionStatus
    prompt: str
    system_prompt: str | None
    # The event stream (step 3.6) resumes after this: no gap, no duplicate.
    last_event_sequence: int
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    runs: list[RunOut]


def execution_out(view: ExecutionView) -> ExecutionOut:
    return ExecutionOut(
        id=view.id,
        experiment={"id": view.experiment_id, "name": view.experiment_name},
        source_execution_id=view.source_execution_id,
        status=view.status,
        prompt=view.prompt,
        system_prompt=view.system_prompt,
        last_event_sequence=view.last_event_sequence,
        created_at=view.created_at,
        started_at=view.started_at,
        completed_at=view.completed_at,
        runs=[
            RunOut(
                id=r.id,
                position=r.position,
                model=RunModelOut(
                    id=r.model_id,
                    display_name=r.display_name,
                    provider=r.provider,
                    provider_model_id=r.provider_model_id,
                ),
                settings=r.settings,
                status=r.status,
                output=r.output,
                finish_reason=r.finish_reason,
                usage=UsageOut(input_tokens=r.input_tokens, output_tokens=r.output_tokens),
                timing=TimingOut(
                    time_to_first_token_ms=r.time_to_first_token_ms,
                    duration_ms=r.duration_ms,
                    started_at=r.started_at,
                    completed_at=r.completed_at,
                ),
                error=RunErrorOut(**r.error) if r.error else None,
            )
            for r in view.runs
        ],
    )


@router.get("/{execution_id}", response_model=ExecutionOut, responses={404: {}})
async def get_execution(
    execution_id: uuid.UUID, user: CurrentUser, session: DbSession
) -> ExecutionOut:
    view = await SqlExecutionReader(session, user.id).get(execution_id)
    if view is None:
        raise NotFoundError("Execution not found.")
    return execution_out(view)
