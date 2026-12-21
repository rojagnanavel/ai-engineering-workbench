"""The worker's real work source: claim queued runs and execute them concurrently."""

import asyncio
import logging
import os
import socket
import time
import uuid

from app.application.execute_run import ExecutorConfig, RunExecutor, RunQueue

logger = logging.getLogger(__name__)


def new_worker_id() -> str:
    """Unique per process start, readable in the database (host:pid:random)."""
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


class RunWorkSource:
    """One poll = recover expired leases (now and then) + fill free slots.

    Runs execute as background tasks, so a slow model never blocks claiming the
    next run. `concurrency` caps how many run at once in this process.
    """

    def __init__(
        self,
        queue: RunQueue,
        executor: RunExecutor,
        config: ExecutorConfig,
        *,
        concurrency: int,
        reap_interval_seconds: float,
    ) -> None:
        self._queue = queue
        self._executor = executor
        self._config = config
        self._concurrency = concurrency
        self._reap_interval = reap_interval_seconds
        self._last_reap = float("-inf")
        self._tasks: set[asyncio.Task[None]] = set()

    @property
    def in_flight(self) -> int:
        return len(self._tasks)

    async def poll(self) -> int:
        now = time.monotonic()
        if now - self._last_reap >= self._reap_interval:
            self._last_reap = now
            recovered = await self._queue.reap_expired()
            if recovered:
                logger.warning("runs_recovered", extra={"ctx": {"count": recovered}})

        claimed = 0
        while len(self._tasks) < self._concurrency:
            run = await self._queue.claim(self._config.worker_id, self._config.lease_seconds)
            if run is None:
                break
            claimed += 1
            logger.info(
                "run_claimed", extra={"ctx": {"run_id": str(run.id), "attempt": run.attempt}}
            )
            task = asyncio.create_task(self._executor.execute(run), name=f"run-{run.id}")
            self._tasks.add(task)
            task.add_done_callback(self._finished)
        return claimed

    def _finished(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (exc := task.exception()) is not None:
            # The run's lease will expire and the reaper settles it (ADR-014).
            logger.error(
                "run_task_crashed",
                extra={"ctx": {"task": task.get_name(), "error_type": type(exc).__name__}},
            )

    async def close(self) -> None:
        """Let in-flight runs finish. The caller's grace timer bounds the wait.

        If the timer cancels us, the runs are cancelled too and left `running`:
        the reaper requeues the ones never submitted and fails the rest as
        outcome_uncertain once their leases expire.
        """
        if self._tasks:
            logger.info("worker_draining", extra={"ctx": {"in_flight": len(self._tasks)}})
            try:
                await asyncio.gather(*self._tasks, return_exceptions=True)
            except asyncio.CancelledError:
                for task in list(self._tasks):
                    task.cancel()
                raise
