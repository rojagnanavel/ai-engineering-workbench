"""WorkerLoop behaviour, with scripted work sources and no real database or timers to wait on."""

import asyncio
import logging
import time

import pytest

from app.infrastructure.workers.loop import WorkerLoop


class ScriptedSource:
    """Returns (or raises) the scripted outcomes in order, then sets `stop`."""

    def __init__(self, outcomes: list[int | Exception], stop: asyncio.Event) -> None:
        self._outcomes = list(outcomes)
        self._stop = stop
        self.calls = 0

    async def close(self) -> None:
        return None

    async def poll(self) -> int:
        self.calls += 1
        outcome = self._outcomes.pop(0)
        if not self._outcomes:
            self._stop.set()
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def make_loop(
    source: ScriptedSource, interval: float = 0.01, max_backoff: float = 0.05
) -> WorkerLoop:
    return WorkerLoop(source, poll_interval_seconds=interval, max_backoff_seconds=max_backoff)


async def test_drains_queue_without_sleeping_between_productive_polls() -> None:
    stop = asyncio.Event()
    # A long interval would make the test slow if the loop slept after productive polls.
    source = ScriptedSource([3, 2, 1, 0], stop)
    started = time.perf_counter()
    await make_loop(source, interval=5.0).run(stop)
    assert source.calls == 4
    assert time.perf_counter() - started < 1.0


async def test_poll_failure_is_logged_and_retried_not_fatal(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # INFO explicitly: "recovered" is an INFO record, and caplog otherwise inherits
    # whatever level an earlier test left (the test passed only in the full suite).
    caplog.set_level(logging.INFO)
    stop = asyncio.Event()
    source = ScriptedSource([ConnectionRefusedError("db down"), ConnectionRefusedError(), 0], stop)
    await make_loop(source).run(stop)
    assert source.calls == 3
    events = [r.getMessage() for r in caplog.records]
    assert events.count("worker_poll_failed") == 2
    assert "worker_poll_recovered" in events


def test_backoff_grows_exponentially_and_is_capped() -> None:
    loop = WorkerLoop(
        ScriptedSource([0], asyncio.Event()), poll_interval_seconds=1.0, max_backoff_seconds=30.0
    )
    assert [loop.backoff_delay(n) for n in (1, 2, 3, 4, 5, 6)] == [2, 4, 8, 16, 30, 30]


async def test_stop_interrupts_a_long_sleep_immediately() -> None:
    stop = asyncio.Event()

    class NeverStops:
        async def close(self) -> None:
            return None

        async def poll(self) -> int:
            return 0

    loop = WorkerLoop(NeverStops(), poll_interval_seconds=60.0, max_backoff_seconds=60.0)
    task = asyncio.create_task(loop.run(stop))
    await asyncio.sleep(0.05)  # let it enter the 60s idle wait
    started = time.perf_counter()
    stop.set()
    await asyncio.wait_for(task, timeout=1.0)
    assert time.perf_counter() - started < 0.5


async def test_stop_lets_in_flight_poll_finish() -> None:
    stop = asyncio.Event()
    finished = asyncio.Event()

    class SlowPoll:
        async def close(self) -> None:
            return None

        async def poll(self) -> int:
            stop.set()  # shutdown requested mid-work
            await asyncio.sleep(0.05)
            finished.set()
            return 1

    await make_loop(SlowPoll()).run(stop)  # type: ignore[arg-type]
    assert finished.is_set()
