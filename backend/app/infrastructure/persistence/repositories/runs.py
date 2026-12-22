"""PostgreSQL-backed run queue (ADR-004, ADR-013, ADR-014).

Every method is one short transaction of its own. Lock order is always
model_runs row first, then the executions row (taken by append_event), so
concurrent transitions of sibling runs can't deadlock.
"""

import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.application.execute_run import (
    ClaimedRun,
    CompletedOutcome,
    FailedOutcome,
    LeaseLostError,
)
from app.domain.experiments import (
    EventType,
    ExecutionStatus,
    ModelRunStatus,
    derive_execution_status,
)
from app.domain.generation import GenerationSettings
from app.domain.providers import Provider
from app.infrastructure.persistence.repositories.events import append_event
from app.infrastructure.persistence.tables import ExecutionRow, ModelRunRow

OUTCOME_UNCERTAIN = "outcome_uncertain"
ATTEMPTS_EXHAUSTED = "attempts_exhausted"


class SqlRunQueue:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], *, max_attempts: int = 3
    ) -> None:
        self._sessions = sessions
        self._max_attempts = max_attempts

    # --- claim -------------------------------------------------------------------

    async def claim(self, worker_id: str, lease_seconds: float) -> ClaimedRun | None:
        async with self._sessions() as session, session.begin():
            # SKIP LOCKED: concurrent workers each take a *different* queued row
            # instead of queueing up behind the same one (or claiming it twice).
            row = await session.scalar(
                select(ModelRunRow)
                .where(ModelRunRow.status == ModelRunStatus.QUEUED.value)
                .order_by(ModelRunRow.created_at, ModelRunRow.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if row is None:
                return None
            row.status = ModelRunStatus.RUNNING.value
            row.lease_owner = worker_id
            row.lease_expires_at = func.now() + timedelta(seconds=lease_seconds)
            row.started_at = func.now()
            row.attempt_count += 1  # safe: the row is locked FOR UPDATE
            await session.flush()
            await append_event(
                session,
                execution_id=row.execution_id,
                event_type=EventType.MODEL_RUN_STARTED,
                model_run_id=row.id,
                payload={"attempt": row.attempt_count},
            )
            execution = await self._refresh_execution(session, row.execution_id)
            return ClaimedRun(
                id=row.id,
                execution_id=row.execution_id,
                user_id=execution.user_id,
                provider=Provider(row.provider),
                provider_model_id=row.provider_model_id,
                prompt=execution.prompt_snapshot,
                system_prompt=execution.system_prompt_snapshot,
                settings=GenerationSettings(**row.settings_snapshot),
                attempt=row.attempt_count,
            )

    # --- while running -------------------------------------------------------------

    async def heartbeat(self, run: ClaimedRun, worker_id: str, lease_seconds: float) -> None:
        async with self._sessions() as session, session.begin():
            await self._owned_update(
                session,
                run,
                worker_id,
                lease_expires_at=func.now() + timedelta(seconds=lease_seconds),
            )

    async def mark_submitted(self, run: ClaimedRun, worker_id: str) -> None:
        async with self._sessions() as session, session.begin():
            await self._owned_update(session, run, worker_id, submitted_at=func.now())

    async def checkpoint(
        self, run: ClaimedRun, worker_id: str, delta: str, output_so_far: str
    ) -> None:
        # The delta event and the output checkpoint commit together: a client
        # replaying events and one reading model_runs.output see the same text.
        async with self._sessions() as session, session.begin():
            await self._owned_update(session, run, worker_id, output=output_so_far)
            await append_event(
                session,
                execution_id=run.execution_id,
                event_type=EventType.MODEL_RUN_DELTA,
                model_run_id=run.id,
                payload={"text": delta},
            )

    # --- terminal transitions --------------------------------------------------------

    async def complete(self, run: ClaimedRun, worker_id: str, outcome: CompletedOutcome) -> None:
        usage = outcome.usage
        async with self._sessions() as session, session.begin():
            await self._owned_update(
                session,
                run,
                worker_id,
                status=ModelRunStatus.COMPLETED.value,
                output=outcome.output,
                finish_reason=outcome.finish_reason,
                input_tokens=usage.input_tokens if usage else None,
                output_tokens=usage.output_tokens if usage else None,
                time_to_first_token_ms=outcome.time_to_first_token_ms,
                duration_ms=outcome.duration_ms,
                completed_at=func.now(),
                lease_owner=None,
                lease_expires_at=None,
            )
            await append_event(
                session,
                execution_id=run.execution_id,
                event_type=EventType.MODEL_RUN_COMPLETED,
                model_run_id=run.id,
                payload={
                    "finish_reason": outcome.finish_reason,
                    "input_tokens": usage.input_tokens if usage else None,
                    "output_tokens": usage.output_tokens if usage else None,
                    "time_to_first_token_ms": outcome.time_to_first_token_ms,
                    "duration_ms": outcome.duration_ms,
                },
            )
            await self._refresh_execution(session, run.execution_id)

    async def fail(self, run: ClaimedRun, worker_id: str, outcome: FailedOutcome) -> None:
        async with self._sessions() as session, session.begin():
            await self._owned_update(
                session,
                run,
                worker_id,
                status=ModelRunStatus.FAILED.value,
                output=outcome.partial_output,
                error_code=outcome.error["code"],
                error=outcome.error,
                time_to_first_token_ms=outcome.time_to_first_token_ms,
                duration_ms=outcome.duration_ms,
                completed_at=func.now(),
                lease_owner=None,
                lease_expires_at=None,
            )
            await append_event(
                session,
                execution_id=run.execution_id,
                event_type=EventType.MODEL_RUN_FAILED,
                model_run_id=run.id,
                payload={
                    "error": outcome.error,
                    "time_to_first_token_ms": outcome.time_to_first_token_ms,
                    "duration_ms": outcome.duration_ms,
                },
            )
            await self._refresh_execution(session, run.execution_id)

    # --- recovery ------------------------------------------------------------------------

    async def reap_expired(self) -> int:
        """Recover runs whose worker vanished (lease expired). ADR-014:

        - never submitted  -> back to queued (safe: the provider never saw it)
        - submitted        -> failed, outcome_uncertain (never blindly resubmit:
                              the provider may have generated and billed it)
        """
        async with self._sessions() as session, session.begin():
            rows = list(
                await session.scalars(
                    select(ModelRunRow)
                    .where(
                        ModelRunRow.status == ModelRunStatus.RUNNING.value,
                        ModelRunRow.lease_expires_at < func.now(),
                    )
                    .order_by(ModelRunRow.lease_expires_at)
                    .limit(50)
                    .with_for_update(skip_locked=True)
                )
            )
            for row in rows:
                if row.submitted_at is None and row.attempt_count < self._max_attempts:
                    row.status = ModelRunStatus.QUEUED.value
                    row.lease_owner = row.lease_expires_at = row.started_at = None
                    await session.flush()
                    await append_event(
                        session,
                        execution_id=row.execution_id,
                        event_type=EventType.MODEL_RUN_QUEUED,
                        model_run_id=row.id,
                        payload={"requeued": True, "reason": "lease_expired"},
                    )
                else:
                    code = OUTCOME_UNCERTAIN if row.submitted_at is not None else ATTEMPTS_EXHAUSTED
                    error = _recovery_error(code, row)
                    row.status = ModelRunStatus.FAILED.value
                    row.error_code = code
                    row.error = error
                    row.completed_at = func.now()
                    row.lease_owner = row.lease_expires_at = None
                    await session.flush()
                    await append_event(
                        session,
                        execution_id=row.execution_id,
                        event_type=EventType.MODEL_RUN_FAILED,
                        model_run_id=row.id,
                        payload={"error": error},
                    )
                await self._refresh_execution(session, row.execution_id)
            return len(rows)

    # --- helpers ---------------------------------------------------------------------------

    async def _owned_update(
        self, session: AsyncSession, run: ClaimedRun, worker_id: str, **values: Any
    ) -> None:
        """Update the run only if this worker still holds a live lease on it."""
        updated = await session.scalar(
            update(ModelRunRow)
            .where(
                ModelRunRow.id == run.id,
                ModelRunRow.lease_owner == worker_id,
                ModelRunRow.status == ModelRunStatus.RUNNING.value,
            )
            .values(**values)
            .returning(ModelRunRow.id)
        )
        if updated is None:
            raise LeaseLostError(str(run.id))

    async def _refresh_execution(
        self, session: AsyncSession, execution_id: uuid.UUID
    ) -> ExecutionRow:
        """Recompute executions.status from its runs (ADR-013), in the caller's transaction.

        Callers have already appended an event, which row-locks the execution, so
        sibling transitions are serialised here and each sees the others' results.
        """
        states = [
            ModelRunStatus(s)
            for s in await session.scalars(
                select(ModelRunRow.status).where(ModelRunRow.execution_id == execution_id)
            )
        ]
        status = derive_execution_status(states)
        execution = await session.scalar(
            select(ExecutionRow)
            .where(ExecutionRow.id == execution_id)
            .execution_options(populate_existing=True)
        )
        if execution is None:  # pragma: no cover  (FK makes this impossible)
            raise LookupError(str(execution_id))
        was_terminal = ExecutionStatus(execution.status).is_terminal
        execution.status = status.value
        if status is not ExecutionStatus.QUEUED and execution.started_at is None:
            execution.started_at = func.now()
        if status.is_terminal and not was_terminal:
            execution.completed_at = func.now()
            await session.flush()
            await append_event(
                session,
                execution_id=execution_id,
                event_type=EventType.EXECUTION_COMPLETED,
                payload={"status": status.value},
            )
        await session.flush()
        return execution


def _recovery_error(code: str, row: ModelRunRow) -> dict[str, Any]:
    message = (
        "The worker stopped after sending this request. The provider may have finished "
        "(and billed) it, so it was not sent again."
        if code == OUTCOME_UNCERTAIN
        else "The run could not be started after several attempts."
    )
    return {
        "code": code,
        "category": "unknown",
        "message": message,
        "retryable": False,
        "retry_after_seconds": None,
        "provider": row.provider,
        "model": row.provider_model_id,
        "provider_request_id": None,
        "diagnostics": {"attempts": row.attempt_count},
    }
