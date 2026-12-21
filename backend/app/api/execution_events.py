"""GET /api/v1/executions/{id}/events: the live event stream (SSE; FR-07, ADR-009, ADR-014).

One code path for live streaming and for replay: the stream always reads the
events table for "sequence > last sent". NOTIFY only says *when* to look.

Resume: a client passes the last sequence it has, as the standard
`Last-Event-ID` header (sent automatically on reconnect) or as `?after=`
(the `last_event_sequence` from GET /executions/{id}). Events are numbered
gap-free per execution, so "after N" never misses or repeats an event.

Browsers' EventSource can't send an Authorization header, so the frontend
reads this stream with fetch() instead (step 3.7).
"""

import json
import time
import uuid
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.deps import CurrentUser
from app.core.config import Settings
from app.core.errors import BadRequestError, NotFoundError
from app.infrastructure.events.notifier import ExecutionNotifier
from app.infrastructure.persistence.repositories.execution_reads import (
    EventView,
    SqlExecutionReader,
)

router = APIRouter(prefix="/api/v1/executions", tags=["executions"])

BATCH_SIZE = 500
RETRY_MS = 3000  # how long a browser waits before reconnecting


def sse_frame(event: EventView) -> str:
    data = json.dumps(
        {
            "sequence": event.sequence,
            "type": event.type,
            "model_run_id": str(event.model_run_id) if event.model_run_id else None,
            "payload": event.payload,
            "occurred_at": event.occurred_at.isoformat(),
        },
        separators=(",", ":"),
    )
    # json.dumps never emits a raw newline, so `data:` stays one line.
    return f"id: {event.sequence}\nevent: {event.type}\ndata: {data}\n\n"


def _resume_point(last_event_id: str | None, after: int | None) -> int:
    if last_event_id is not None:
        # The header wins: on reconnect it's newer than the URL the stream started with.
        if not last_event_id.isdigit() or len(last_event_id) > 18:
            raise BadRequestError("Last-Event-ID must be a non-negative integer.")
        return int(last_event_id)
    return after or 0


@router.get(
    "/{execution_id}/events",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}, 400: {}, 404: {}},
)
async def stream_events(
    execution_id: uuid.UUID,
    request: Request,
    user: CurrentUser,
    after: Annotated[int | None, Query(ge=0)] = None,
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
) -> StreamingResponse:
    settings: Settings = request.app.state.settings
    sessions: async_sessionmaker[AsyncSession] = request.app.state.db_sessions
    notifier: ExecutionNotifier = request.app.state.notifier
    resume_after = _resume_point(last_event_id, after)

    # Checked before the response starts, so a foreign or unknown ID is a normal
    # 404 (the same body either way), not a stream that ends at once.
    async with sessions() as session:
        if await SqlExecutionReader(session, user.id).position(execution_id) is None:
            raise NotFoundError("Execution not found.")

    async def events() -> AsyncIterator[str]:
        sent = resume_after
        started = last_write = time.monotonic()
        yield f"retry: {RETRY_MS}\n\n"
        with notifier.subscribe(execution_id) as subscription:
            while True:
                # A short session per read: no database connection is held while waiting.
                async with sessions() as session:
                    reader = SqlExecutionReader(session, user.id)
                    # Position first: if the execution is already terminal here, every
                    # event (execution.completed included) is committed and readable below.
                    position = await reader.position(execution_id)
                    batch = await reader.events_after(execution_id, sent, BATCH_SIZE)
                if position is None:
                    return  # deleted while streaming
                for event in batch:
                    yield sse_frame(event)
                    sent = event.sequence
                if batch:
                    last_write = time.monotonic()
                    if len(batch) == BATCH_SIZE:
                        continue  # more to replay: don't wait
                if position.status.is_terminal and sent >= position.last_event_sequence:
                    return  # finished and fully delivered
                now = time.monotonic()
                remaining = settings.sse_max_duration_seconds - (now - started)
                if remaining <= 0:
                    return  # the client reconnects with Last-Event-ID
                until_heartbeat = settings.sse_heartbeat_seconds - (now - last_write)
                woken = await subscription.wait(
                    max(0.0, min(settings.sse_poll_interval_seconds, until_heartbeat, remaining))
                )
                if not woken and time.monotonic() - last_write >= settings.sse_heartbeat_seconds:
                    yield ": keep-alive\n\n"
                    last_write = time.monotonic()

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            # Tells nginx-style proxies not to buffer, or events arrive in bursts.
            "X-Accel-Buffering": "no",
        },
    )
