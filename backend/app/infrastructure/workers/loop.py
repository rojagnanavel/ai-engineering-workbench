"""The worker's polling loop, independent of what the work is.

Separating the *loop* (when to poll, how to back off, how to stop) from the
*work source* (what one poll does) lets the loop be tested deterministically
now, and lets step 3.4 plug in "claim and execute queued model runs" without
touching shutdown or backoff logic.
"""

import asyncio
import contextlib
import logging
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncEngine

from app.infrastructure.persistence.database import ping

logger = logging.getLogger(__name__)


class WorkSource(Protocol):
    async def poll(self) -> int:
        """Do one round of work and return how many items were handled.

        0 means "nothing to do", so the loop sleeps. A positive value means
        there may be more, so the loop polls again immediately (no idle delay
        while a queue is draining). Raising means "temporarily broken", so the
        loop backs off.
        """
        ...

    async def close(self) -> None:
        """Called once after polling stops: finish or hand back in-flight work."""
        ...


class IdleWorkSource:
    """Placeholder until step 3.4: verifies DB connectivity and handles nothing.

    Pinging on each poll means a database outage shows up in worker logs and
    backoff behaves exactly as it will once real claiming exists.
    """

    def __init__(self, engine: AsyncEngine, timeout_seconds: float = 2.0) -> None:
        self._engine = engine
        self._timeout_seconds = timeout_seconds

    async def poll(self) -> int:
        await ping(self._engine, self._timeout_seconds)
        return 0

    async def close(self) -> None:
        return None


class WorkerLoop:
    def __init__(
        self,
        source: WorkSource,
        *,
        poll_interval_seconds: float,
        max_backoff_seconds: float,
    ) -> None:
        self._source = source
        self._poll_interval = poll_interval_seconds
        self._max_backoff = max_backoff_seconds

    def backoff_delay(self, consecutive_failures: int) -> float:
        """Exponential backoff: interval * 2^n, capped.

        Without the cap, a long outage would leave workers sleeping for minutes
        after the database recovers. Without the exponent, a crowd of workers
        would hammer a struggling database every second.
        """
        return float(min(self._poll_interval * 2**consecutive_failures, self._max_backoff))

    async def run(self, stop: asyncio.Event) -> None:
        logger.info("worker_started")
        failures = 0
        while not stop.is_set():
            try:
                handled = await self._source.poll()
            except Exception as exc:
                failures += 1
                delay = self.backoff_delay(failures)
                logger.warning(
                    "worker_poll_failed",
                    extra={
                        "ctx": {
                            "error_type": type(exc).__name__,
                            "consecutive_failures": failures,
                            "retry_in_seconds": delay,
                        }
                    },
                )
                await _wait_or_stop(stop, delay)
                continue

            if failures:
                logger.info("worker_poll_recovered", extra={"ctx": {"after_failures": failures}})
                failures = 0
            if handled == 0:
                await _wait_or_stop(stop, self._poll_interval)
        await self._source.close()
        logger.info("worker_stopped")


async def _wait_or_stop(stop: asyncio.Event, seconds: float) -> None:
    """Sleep, but wake immediately when shutdown is requested.

    A plain asyncio.sleep() would make SIGTERM wait out the full interval,
    which during backoff could be 30 seconds.
    """
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), timeout=seconds)
