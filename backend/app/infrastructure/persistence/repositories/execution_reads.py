"""Owner-scoped reads for the results view (FR-07, FR-12; TDD §5).

These are queries, not domain operations, so they return plain read models
shaped for the API rather than going through a use case.

Consistency rule for the execution detail: the runs' output and the
execution's `event_seq` must come from the same snapshot. A client loads this,
then opens the event stream "after sequence N". If the output were newer than
N, the replayed deltas would duplicate text; if older, text would be missing.
Under READ COMMITTED every *statement* sees one snapshot, so the execution,
its runs and event_seq are read in a single statement.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.experiments import ExecutionStatus, ModelRunStatus
from app.infrastructure.persistence.tables import (
    ExecutionEventRow,
    ExecutionRow,
    ExperimentRow,
    ModelRunRow,
)

# The error fields a user may see. Diagnostics stay server-side (logs, support).
PUBLIC_ERROR_FIELDS = (
    "code",
    "category",
    "message",
    "retryable",
    "retry_after_seconds",
    "provider_request_id",
)


@dataclass(frozen=True, slots=True)
class RunView:
    id: uuid.UUID
    position: int
    model_id: uuid.UUID
    display_name: str
    provider: str
    provider_model_id: str
    settings: dict[str, Any]
    status: ModelRunStatus
    output: str | None
    finish_reason: str | None
    input_tokens: int | None
    output_tokens: int | None
    time_to_first_token_ms: int | None
    duration_ms: int | None
    error: dict[str, Any] | None
    started_at: datetime | None
    completed_at: datetime | None


@dataclass(frozen=True, slots=True)
class ExecutionView:
    id: uuid.UUID
    experiment_id: uuid.UUID
    experiment_name: str
    source_execution_id: uuid.UUID | None
    status: ExecutionStatus
    prompt: str
    system_prompt: str | None
    last_event_sequence: int
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    runs: tuple[RunView, ...]


@dataclass(frozen=True, slots=True)
class StreamPosition:
    status: ExecutionStatus
    last_event_sequence: int


@dataclass(frozen=True, slots=True)
class EventView:
    sequence: int
    type: str
    model_run_id: uuid.UUID | None
    payload: dict[str, Any]
    occurred_at: datetime


@dataclass(frozen=True, slots=True)
class ExecutionListItem:
    id: uuid.UUID
    status: ExecutionStatus
    created_at: datetime
    completed_at: datetime | None


class SqlExecutionReader:
    def __init__(self, session: AsyncSession, owner_id: uuid.UUID) -> None:
        self._session = session
        self._owner_id = owner_id

    async def get(self, execution_id: uuid.UUID) -> ExecutionView | None:
        rows = (
            await self._session.execute(
                select(ExecutionRow, ExperimentRow.name, ModelRunRow)
                .join(ExperimentRow, ExperimentRow.id == ExecutionRow.experiment_id)
                .join(ModelRunRow, ModelRunRow.execution_id == ExecutionRow.id)
                .where(ExecutionRow.id == execution_id, ExecutionRow.user_id == self._owner_id)
                .order_by(ModelRunRow.position)
                # Rows may already be in this session from an earlier statement.
                .execution_options(populate_existing=True)
            )
        ).all()
        if not rows:
            return None
        execution, name, _ = rows[0]
        return ExecutionView(
            id=execution.id,
            experiment_id=execution.experiment_id,
            experiment_name=name,
            source_execution_id=execution.source_execution_id,
            status=ExecutionStatus(execution.status),
            prompt=execution.prompt_snapshot,
            system_prompt=execution.system_prompt_snapshot,
            last_event_sequence=execution.event_seq,
            created_at=execution.created_at,
            started_at=execution.started_at,
            completed_at=execution.completed_at,
            runs=tuple(_run_view(run) for _, _, run in rows),
        )

    async def position(self, execution_id: uuid.UUID) -> StreamPosition | None:
        row = (
            await self._session.execute(
                select(ExecutionRow.status, ExecutionRow.event_seq).where(
                    ExecutionRow.id == execution_id, ExecutionRow.user_id == self._owner_id
                )
            )
        ).one_or_none()
        if row is None:
            return None
        return StreamPosition(ExecutionStatus(row.status), row.event_seq)

    async def events_after(
        self, execution_id: uuid.UUID, after: int, limit: int
    ) -> list[EventView]:
        rows = await self._session.scalars(
            select(ExecutionEventRow)
            .join(ExecutionRow, ExecutionRow.id == ExecutionEventRow.execution_id)
            .where(
                ExecutionRow.id == execution_id,
                ExecutionRow.user_id == self._owner_id,
                ExecutionEventRow.sequence > after,
            )
            .order_by(ExecutionEventRow.sequence)
            .limit(limit)
        )
        return [
            EventView(
                sequence=row.sequence,
                type=row.event_type,
                model_run_id=row.model_run_id,
                payload=public_payload(row.payload),
                occurred_at=row.occurred_at,
            )
            for row in rows
        ]

    async def latest_by_experiment(
        self, experiment_ids: list[uuid.UUID]
    ) -> dict[uuid.UUID, ExecutionListItem]:
        """Each experiment's most recent execution, in one query (DISTINCT ON)."""
        if not experiment_ids:
            return {}
        rows = await self._session.scalars(
            select(ExecutionRow)
            .where(
                ExecutionRow.user_id == self._owner_id,
                ExecutionRow.experiment_id.in_(experiment_ids),
            )
            .ext(distinct_on(ExecutionRow.experiment_id))
            .order_by(
                ExecutionRow.experiment_id, ExecutionRow.created_at.desc(), ExecutionRow.id.desc()
            )
        )
        return {row.experiment_id: _list_item(row) for row in rows}

    async def list_for_experiment(
        self, experiment_id: uuid.UUID, limit: int = 20
    ) -> list[ExecutionListItem]:
        rows = await self._session.scalars(
            select(ExecutionRow)
            .where(
                ExecutionRow.user_id == self._owner_id, ExecutionRow.experiment_id == experiment_id
            )
            .order_by(ExecutionRow.created_at.desc(), ExecutionRow.id.desc())
            .limit(limit)
        )
        return [_list_item(row) for row in rows]


def public_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Event payloads as users may see them: error diagnostics removed."""
    error = payload.get("error")
    if isinstance(error, dict):
        return {**payload, "error": {key: error.get(key) for key in PUBLIC_ERROR_FIELDS}}
    return payload


def _list_item(row: ExecutionRow) -> ExecutionListItem:
    return ExecutionListItem(
        id=row.id,
        status=ExecutionStatus(row.status),
        created_at=row.created_at,
        completed_at=row.completed_at,
    )


def _run_view(run: ModelRunRow) -> RunView:
    snapshot = run.model_snapshot
    return RunView(
        id=run.id,
        position=run.position,
        model_id=run.model_id,
        # From the snapshot, not the live catalogue: a later rename or retirement
        # doesn't rewrite what this run was (TDD §3).
        display_name=snapshot.get("display_name", run.provider_model_id),
        provider=run.provider,
        provider_model_id=run.provider_model_id,
        settings=dict(run.settings_snapshot),
        status=ModelRunStatus(run.status),
        output=run.output,
        finish_reason=run.finish_reason,
        input_tokens=run.input_tokens,
        output_tokens=run.output_tokens,
        time_to_first_token_ms=run.time_to_first_token_ms,
        duration_ms=run.duration_ms,
        error={key: run.error.get(key) for key in PUBLIC_ERROR_FIELDS} if run.error else None,
        started_at=run.started_at,
        completed_at=run.completed_at,
    )
