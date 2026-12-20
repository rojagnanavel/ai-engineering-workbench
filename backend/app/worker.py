"""Worker process entrypoint (ADR-001: same package as the API, separate process).

Run locally:  uv run python -m app.worker

Shutdown contract (what Docker and orchestrators rely on):
1. The first SIGTERM or SIGINT stops polling for new work. Work already in
   progress gets up to WORKER_SHUTDOWN_GRACE_SECONDS to finish.
2. If the grace period runs out, or a second signal arrives, in-flight work is
   cancelled and the process exits.
3. Exit code 0 means a clean stop.

Step 3.4 relies on this: a run interrupted *before* provider submission can be
safely requeued, while one interrupted *after* submission is marked
outcome_uncertain (ADR-014). Stopping cleanly keeps the second case rare.
"""

import asyncio
import logging
import signal
import sys

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.infrastructure.persistence.database import create_engine
from app.infrastructure.workers.loop import IdleWorkSource, WorkerLoop

logger = logging.getLogger("app.worker")


async def run_worker(settings: Settings) -> None:
    engine = create_engine(settings)
    stop = asyncio.Event()
    loop = WorkerLoop(
        IdleWorkSource(engine),
        poll_interval_seconds=settings.worker_poll_interval_seconds,
        max_backoff_seconds=settings.worker_max_backoff_seconds,
    )
    task = asyncio.create_task(loop.run(stop), name="worker-loop")

    def on_signal(signum: int) -> None:
        name = signal.Signals(signum).name
        if not stop.is_set():
            logger.info("worker_shutdown_requested", extra={"ctx": {"signal": name}})
            stop.set()
        else:
            logger.warning("worker_forced_shutdown", extra={"ctx": {"signal": name}})
            task.cancel()

    event_loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        event_loop.add_signal_handler(sig, on_signal, sig)

    stop_requested = asyncio.create_task(stop.wait(), name="stop-requested")
    try:
        # Wake on whichever comes first: a shutdown signal, or the loop ending
        # by itself (a crash). Waiting on the signal alone would hang forever
        # if the loop died.
        await asyncio.wait({task, stop_requested}, return_when=asyncio.FIRST_COMPLETED)
        if not task.done():
            # The grace timer starts only once shutdown is requested.
            try:
                await asyncio.wait_for(asyncio.shield(task), settings.worker_shutdown_grace_seconds)
            except TimeoutError:
                logger.warning("worker_grace_period_exceeded")
                task.cancel()
    finally:
        stop_requested.cancel()
        if not task.done():
            task.cancel()
        # Surface a crash in the loop itself instead of hiding it behind a clean exit.
        results = await asyncio.gather(task, return_exceptions=True)
        await engine.dispose()
        for result in results:
            if isinstance(result, Exception):
                raise result


def main() -> int:
    settings = get_settings()
    configure_logging(settings.log_level)
    try:
        asyncio.run(run_worker(settings))
    except Exception:
        logger.exception("worker_crashed")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
