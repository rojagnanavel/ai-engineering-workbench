"""Appending execution events with gap-free, commit-ordered sequences (ADR-014)."""

import uuid
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.experiments import EventType
from app.infrastructure.persistence.tables import ExecutionEventRow, ExecutionRow

# Wake-up channel for SSE (ADR-009). The payload is the execution ID only, never content.
EVENTS_CHANNEL = "execution_events"


async def append_event(
    session: AsyncSession,
    *,
    execution_id: uuid.UUID,
    event_type: EventType,
    payload: dict[str, Any] | None = None,
    model_run_id: uuid.UUID | None = None,
) -> int:
    """Add an event in the caller's transaction and return its sequence number.

    The UPDATE takes a row lock on the execution until the caller commits. A second
    writer for the same execution waits on that lock, then reads the incremented
    counter. So sequence N+1 can't commit before N, and an SSE reader that has seen
    N never misses an event that commits later. (A global auto-increment ID can't
    promise that: id 12 may commit and be read before id 11 commits.)

    Keep the caller's transaction short: the lock is held until commit.
    """
    if event_type.is_model_run_event and model_run_id is None:
        raise ValueError(f"{event_type} events need a model_run_id")
    if not event_type.is_model_run_event and model_run_id is not None:
        raise ValueError(f"{event_type} events must not have a model_run_id")
    sequence: int | None = await session.scalar(
        update(ExecutionRow)
        .where(ExecutionRow.id == execution_id)
        .values(event_seq=ExecutionRow.event_seq + 1)
        .returning(ExecutionRow.event_seq)
    )
    if sequence is None:
        raise LookupError(f"execution {execution_id} does not exist")
    session.add(
        ExecutionEventRow(
            execution_id=execution_id,
            sequence=sequence,
            model_run_id=model_run_id,
            event_type=event_type.value,
            payload=payload or {},
        )
    )
    # NOTIFY is transactional: Postgres delivers it only when this transaction
    # commits (never on rollback), and merges identical notifications sent in the
    # same transaction. So listeners are woken exactly when the event is readable.
    await session.execute(select(func.pg_notify(EVENTS_CHANNEL, str(execution_id))))
    await session.flush()
    return sequence
