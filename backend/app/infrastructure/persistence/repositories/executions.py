"""Owner-scoped execution persistence for starting runs (ADR-010, ADR-014)."""

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.start_experiment import ExecutionSummary, PlannedRun, RunSummary
from app.domain.experiments import (
    EventType,
    ExecutionStatus,
    ModelRunStatus,
    derive_execution_status,
)
from app.domain.generation import GenerationSettings
from app.infrastructure.persistence.repositories.events import append_event
from app.infrastructure.persistence.tables import ExecutionRow, ExperimentRow, ModelRunRow


def settings_snapshot(settings: GenerationSettings) -> dict[str, Any]:
    values = {
        "temperature": settings.temperature,
        "top_p": settings.top_p,
        "max_output_tokens": settings.max_output_tokens,
    }
    return {key: value for key, value in values.items() if value is not None}


def model_snapshot(run: PlannedRun) -> dict[str, Any]:
    """What's needed to interpret this run later, even after the catalogue changes (TDD §3)."""
    model = run.model
    return {
        "model_id": str(model.id),
        "provider": model.provider.value,
        "provider_model_id": model.provider_model_id,
        "display_name": model.display_name,
        "status": model.status.value,
        "context_window": model.context_window,
        "max_output_tokens": model.max_output_tokens,
        "capabilities": model.capabilities.model_dump(mode="json", exclude_none=True),
    }


class SqlExecutionStore:
    """ExecutionStore for one owner. Never commits: the use case owns the transaction."""

    def __init__(self, session: AsyncSession, owner_id: uuid.UUID) -> None:
        self._session = session
        self._owner_id = owner_id

    async def lock_idempotency_key(self, key: str) -> None:
        # A transaction-scoped advisory lock on (owner, key): released automatically
        # at commit or rollback. Requests with *different* keys never wait for each other.
        await self._session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
            {"lock_key": f"execution-idempotency:{self._owner_id}:{key}"},
        )

    async def lock_and_count_active(self) -> int:
        await self._session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
            {"lock_key": f"execution-start:{self._owner_id}"},
        )
        active = [status.value for status in ExecutionStatus if not status.is_terminal]
        count = await self._session.scalar(
            select(func.count())
            .select_from(ExecutionRow)
            .where(ExecutionRow.user_id == self._owner_id, ExecutionRow.status.in_(active))
        )
        return count or 0

    async def find_by_idempotency_key(self, key: str) -> ExecutionSummary | None:
        row = await self._session.execute(
            select(ExecutionRow, ExperimentRow.name)
            .join(ExperimentRow, ExperimentRow.id == ExecutionRow.experiment_id)
            .where(ExecutionRow.user_id == self._owner_id, ExecutionRow.idempotency_key == key)
        )
        found = row.one_or_none()
        if found is None:
            return None
        execution, experiment_name = found
        runs = await self._session.scalars(
            select(ModelRunRow)
            .where(ModelRunRow.execution_id == execution.id)
            .order_by(ModelRunRow.position)
        )
        return self._summary(execution, experiment_name, list(runs))

    async def create(
        self,
        *,
        experiment_id: uuid.UUID,
        experiment_name: str,
        idempotency_key: str,
        request_fingerprint: str,
        prompt: str,
        system_prompt: str | None,
        runs: Sequence[PlannedRun],
    ) -> ExecutionSummary:
        snapshots = [
            {
                "position": run.position,
                "settings": settings_snapshot(run.settings),
                **model_snapshot(run),
            }
            for run in runs
        ]
        execution = ExecutionRow(
            experiment_id=experiment_id,
            user_id=self._owner_id,
            status=derive_execution_status([ModelRunStatus.QUEUED] * len(runs)).value,
            idempotency_key=idempotency_key,
            request_fingerprint=request_fingerprint,
            prompt_snapshot=prompt,
            system_prompt_snapshot=system_prompt,
            config_snapshot={"version": 1, "models": snapshots},
        )
        self._session.add(execution)
        await self._session.flush()
        run_rows = [
            ModelRunRow(
                execution_id=execution.id,
                model_id=run.model.id,
                position=run.position,
                provider=run.model.provider.value,
                provider_model_id=run.model.provider_model_id,
                model_snapshot=model_snapshot(run),
                settings_snapshot=settings_snapshot(run.settings),
                status=ModelRunStatus.QUEUED.value,
            )
            for run in runs
        ]
        self._session.add_all(run_rows)
        await self._session.flush()
        # The first events, in the same transaction (TDD §7 event types).
        await append_event(
            self._session,
            execution_id=execution.id,
            event_type=EventType.EXECUTION_ACCEPTED,
            payload={"run_count": len(run_rows)},
        )
        for row in run_rows:
            await append_event(
                self._session,
                execution_id=execution.id,
                event_type=EventType.MODEL_RUN_QUEUED,
                model_run_id=row.id,
                payload={"position": row.position, "model_id": str(row.model_id)},
            )
        return self._summary(execution, experiment_name, run_rows)

    @staticmethod
    def _summary(
        execution: ExecutionRow, experiment_name: str, runs: list[ModelRunRow]
    ) -> ExecutionSummary:
        return ExecutionSummary(
            id=execution.id,
            experiment_id=execution.experiment_id,
            experiment_name=experiment_name,
            status=ExecutionStatus(execution.status),
            request_fingerprint=execution.request_fingerprint,
            runs=tuple(
                RunSummary(
                    id=r.id,
                    model_id=r.model_id,
                    position=r.position,
                    status=ModelRunStatus(r.status),
                )
                for r in sorted(runs, key=lambda r: r.position)
            ),
        )


__all__ = ["SqlExecutionStore"]
