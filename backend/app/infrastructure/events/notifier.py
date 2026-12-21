"""One shared LISTEN connection per API process, fanned out to SSE subscribers (ADR-009).

Why one connection and not one per subscriber: a LISTEN connection is held for
the whole life of a stream. With one per browser tab, 50 open tabs would take
50 database connections that do nothing but wait. Here the whole process uses
one, and a subscriber holds no database connection while idle.

Notifications are only wake-up hints. Subscribers always read the events table
for anything after their last sequence, so a lost or duplicate notification
can't lose or duplicate data: at worst it delays an update until the
subscriber's fallback poll.
"""

import asyncio
import contextlib
import logging
import uuid
from collections import defaultdict
from collections.abc import Iterator

import asyncpg  # type: ignore[import-untyped]

from app.infrastructure.persistence.repositories.events import EVENTS_CHANNEL

logger = logging.getLogger(__name__)


class Subscription:
    def __init__(self) -> None:
        self._woken = asyncio.Event()

    def wake(self) -> None:
        self._woken.set()

    async def wait(self, seconds: float) -> bool:
        """Wait for a wake-up or the timeout. True if woken (then reset)."""
        try:
            await asyncio.wait_for(self._woken.wait(), seconds)
        except TimeoutError:
            return False
        self._woken.clear()
        return True


class ExecutionNotifier:
    def __init__(
        self,
        dsn: str,
        *,
        connect_timeout_seconds: float = 5.0,
        health_check_seconds: float = 30.0,
        max_backoff_seconds: float = 30.0,
    ) -> None:
        self._dsn = dsn
        self._connect_timeout = connect_timeout_seconds
        self._health_check = health_check_seconds
        self._max_backoff = max_backoff_seconds
        self._subscribers: defaultdict[uuid.UUID, set[Subscription]] = defaultdict(set)
        self._task: asyncio.Task[None] | None = None
        self.connected = asyncio.Event()

    # --- subscribers -----------------------------------------------------------------

    @contextlib.contextmanager
    def subscribe(self, execution_id: uuid.UUID) -> Iterator[Subscription]:
        """Register *before* the first read, so no notification falls in between."""
        subscription = Subscription()
        self._subscribers[execution_id].add(subscription)
        try:
            yield subscription
        finally:
            subs = self._subscribers.get(execution_id)
            if subs is not None:
                subs.discard(subscription)
                if not subs:
                    del self._subscribers[execution_id]

    @property
    def subscriber_count(self) -> int:
        return sum(len(s) for s in self._subscribers.values())

    def _wake(self, execution_id: uuid.UUID) -> None:
        for subscription in self._subscribers.get(execution_id, ()):
            subscription.wake()

    def _wake_all(self) -> None:
        for subs in self._subscribers.values():
            for subscription in subs:
                subscription.wake()

    def _on_notification(self, _conn: object, _pid: int, _channel: str, payload: str) -> None:
        try:
            execution_id = uuid.UUID(payload)
        except ValueError:
            logger.warning("notification_ignored", extra={"ctx": {"reason": "bad_payload"}})
            return
        self._wake(execution_id)

    # --- connection lifecycle -----------------------------------------------------------

    def start(self) -> None:
        # Doesn't wait for the database: like the API itself, the listener starts
        # even if Postgres is down and connects when it can. Until then,
        # subscribers fall back to polling.
        self._task = asyncio.create_task(self._run(), name="execution-notifier")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _run(self) -> None:
        failures = 0
        while True:
            try:
                await self._listen()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                failures += 1
                delay = min(2**failures * 0.5, self._max_backoff)
                logger.warning(
                    "notifier_disconnected",
                    extra={"ctx": {"error_type": type(exc).__name__, "retry_in_seconds": delay}},
                )
                await asyncio.sleep(delay)
            else:
                failures = 0

    async def _listen(self) -> None:
        connection = await asyncpg.connect(self._dsn, timeout=self._connect_timeout)
        lost = asyncio.Event()
        connection.add_termination_listener(lambda _conn: lost.set())
        try:
            await connection.add_listener(EVENTS_CHANNEL, self._on_notification)
            self.connected.set()
            logger.info("notifier_listening", extra={"ctx": {"channel": EVENTS_CHANNEL}})
            # Notifications sent while we were disconnected are gone: everyone re-reads.
            self._wake_all()
            while not lost.is_set():
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(lost.wait(), self._health_check)
                if not lost.is_set():
                    # A silently dead TCP connection never terminates on its own.
                    await connection.fetchval("SELECT 1", timeout=self._connect_timeout)
            raise ConnectionError("listen connection terminated")
        finally:
            self.connected.clear()
            self._wake_all()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(connection.close(), self._connect_timeout)
