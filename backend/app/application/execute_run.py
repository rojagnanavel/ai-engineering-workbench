"""Execute one claimed model run (TDD §7, ADR-009, ADR-014).

Lifecycle of a run inside the worker:
  claim (queued -> running, lease taken)          one short transaction
  mark_submitted (submitted_at = now)             committed BEFORE the provider call
  stream: deltas coalesced, flushed ~every 100 ms  one short transaction per flush
  complete | fail (+ event + execution status)     one short transaction
No database transaction is ever open while waiting on the provider (TDD §5).
"""

import asyncio
import contextlib
import logging
import time
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import aclosing
from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import SecretStr

from app.domain.generation import (
    GenerationRequest,
    GenerationSettings,
    ProviderAdapter,
    ProviderError,
    ProviderErrorCode,
    StreamCompleted,
    StreamEvent,
    TextDelta,
    UsageMetadata,
)
from app.domain.providers import Provider

logger = logging.getLogger(__name__)


# --- ports ---------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ClaimedRun:
    id: uuid.UUID
    execution_id: uuid.UUID
    user_id: uuid.UUID
    provider: Provider
    provider_model_id: str
    prompt: str
    system_prompt: str | None
    settings: GenerationSettings
    attempt: int


@dataclass(frozen=True, slots=True)
class CompletedOutcome:
    output: str
    usage: UsageMetadata | None
    finish_reason: str | None
    provider_request_id: str | None
    time_to_first_token_ms: int | None
    duration_ms: int


@dataclass(frozen=True, slots=True)
class FailedOutcome:
    error: dict[str, Any]  # ProviderError.to_dict() shape
    partial_output: str | None
    time_to_first_token_ms: int | None
    duration_ms: int


class LeaseLostError(Exception):
    """This worker no longer owns the run (the reaper took it). Stop without writing."""


class RunQueue(Protocol):
    async def claim(self, worker_id: str, lease_seconds: float) -> ClaimedRun | None: ...

    async def heartbeat(self, run: ClaimedRun, worker_id: str, lease_seconds: float) -> None: ...

    async def mark_submitted(self, run: ClaimedRun, worker_id: str) -> None: ...

    async def checkpoint(
        self, run: ClaimedRun, worker_id: str, delta: str, output_so_far: str
    ) -> None: ...

    async def complete(
        self, run: ClaimedRun, worker_id: str, outcome: CompletedOutcome
    ) -> None: ...

    async def fail(self, run: ClaimedRun, worker_id: str, outcome: FailedOutcome) -> None: ...

    async def reap_expired(self) -> int: ...


class AdapterLookup(Protocol):
    def get(self, provider: Provider) -> ProviderAdapter: ...


class CredentialSource(Protocol):
    async def for_run(self, run: ClaimedRun) -> SecretStr: ...


# --- executor --------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ExecutorConfig:
    worker_id: str
    lease_seconds: float
    run_timeout_seconds: float
    flush_interval_seconds: float
    flush_max_chars: int


class RunExecutor:
    def __init__(
        self,
        queue: RunQueue,
        adapters: AdapterLookup,
        credentials: CredentialSource,
        config: ExecutorConfig,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._queue = queue
        self._adapters = adapters
        self._credentials = credentials
        self._config = config
        self._clock = clock

    async def execute(self, run: ClaimedRun) -> None:
        heartbeat = asyncio.create_task(self._heartbeat(run), name=f"heartbeat-{run.id}")
        try:
            await self._execute(run)
        except LeaseLostError:
            logger.warning("run_lease_lost", extra={"ctx": {"run_id": str(run.id)}})
        finally:
            heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError, LeaseLostError):
                await heartbeat

    async def _heartbeat(self, run: ClaimedRun) -> None:
        # Keeps the lease alive while the provider is silent (a slow first token,
        # a non-streaming model). Without it, a healthy but quiet run would look
        # abandoned and the reaper would fail it as outcome_uncertain.
        interval = self._config.lease_seconds / 3
        while True:
            await asyncio.sleep(interval)
            try:
                await self._queue.heartbeat(run, self._config.worker_id, self._config.lease_seconds)
            except LeaseLostError:
                return
            except Exception:
                # A database blip: keep trying. Two more chances before the lease expires.
                logger.warning("run_heartbeat_failed", extra={"ctx": {"run_id": str(run.id)}})

    async def _execute(self, run: ClaimedRun) -> None:
        worker = self._config.worker_id
        started = self._clock()
        output: list[str] = []
        buffer: list[str] = []
        first_token_ms: int | None = None
        last_flush = started

        def elapsed_ms() -> int:
            return round((self._clock() - started) * 1000)

        async def flush() -> None:
            nonlocal last_flush
            last_flush = self._clock()
            if buffer:
                delta = "".join(buffer)
                buffer.clear()
                await self._queue.checkpoint(run, worker, delta, "".join(output))

        async def fail(error: ProviderError) -> None:
            await flush()
            await self._queue.fail(
                run,
                worker,
                FailedOutcome(
                    error.to_dict(), "".join(output) or None, first_token_ms, elapsed_ms()
                ),
            )
            logger.info(
                "run_failed", extra={"ctx": {"run_id": str(run.id), "code": error.code.value}}
            )

        try:
            adapter = self._adapters.get(run.provider)
        except LookupError:
            await fail(
                ProviderError(
                    ProviderErrorCode.PROVIDER_UNAVAILABLE,
                    provider=run.provider.value,
                    model=run.provider_model_id,
                )
            )
            return

        try:
            credential = await self._credentials.for_run(run)
        except ProviderError as error:
            await fail(error)
            return
        request = GenerationRequest(
            provider_model_id=run.provider_model_id,
            prompt=run.prompt,
            system_prompt=run.system_prompt,
            settings=run.settings,
            request_id=str(run.id),
        )
        # ADR-014: from this commit on, the reaper treats the run as possibly
        # billed and will never resubmit it.
        await self._queue.mark_submitted(run, worker)

        try:
            async with asyncio.timeout(self._config.run_timeout_seconds):
                async with (
                    aclosing(adapter.stream(request, credential)) as events,
                    # Closed too: `return` inside `async for` would leave it suspended.
                    aclosing(
                        self._with_flush_timer(events, buffer, lambda: last_flush, flush)
                    ) as timed,
                ):
                    async for event in timed:
                        match event:
                            case TextDelta(text=text):
                                if first_token_ms is None:
                                    first_token_ms = elapsed_ms()
                                output.append(text)
                                buffer.append(text)
                                due = (
                                    self._clock() - last_flush
                                    >= self._config.flush_interval_seconds
                                )
                                if due or sum(map(len, buffer)) >= self._config.flush_max_chars:
                                    await flush()
                            case StreamCompleted(
                                usage=usage, finish_reason=reason, provider_request_id=rid
                            ):
                                await flush()
                                await self._queue.complete(
                                    run,
                                    worker,
                                    CompletedOutcome(
                                        "".join(output),
                                        usage,
                                        reason,
                                        rid,
                                        first_token_ms,
                                        elapsed_ms(),
                                    ),
                                )
                                logger.info("run_completed", extra={"ctx": {"run_id": str(run.id)}})
                                return
            raise ProviderError(  # the stream ended without its completion event
                ProviderErrorCode.UNKNOWN, provider=run.provider.value, model=run.provider_model_id
            )
        except ProviderError as error:
            await fail(error)
        except TimeoutError:
            limit = self._config.run_timeout_seconds
            await fail(
                ProviderError(
                    ProviderErrorCode.TIMEOUT,
                    provider=run.provider.value,
                    model=run.provider_model_id,
                    message=f"The run exceeded the {limit:g}-second time limit.",
                    # It was submitted, so retrying could bill twice (TDD §7): not retried.
                    retryable=False,
                    diagnostics={"limit_seconds": self._config.run_timeout_seconds},
                )
            )
        except LeaseLostError:
            raise
        except Exception as exc:
            # A bug or an adapter breaking its contract. The run must still end:
            # leaving it "running" would hang the execution forever.
            logger.exception("run_crashed", extra={"ctx": {"run_id": str(run.id)}})
            await fail(
                ProviderError(
                    ProviderErrorCode.UNKNOWN,
                    provider=run.provider.value,
                    model=run.provider_model_id,
                    diagnostics={"error_type": type(exc).__name__},
                )
            )

    async def _with_flush_timer(
        self,
        events: AsyncGenerator[StreamEvent],
        buffer: list[str],
        last_flush: Callable[[], float],
        flush: Callable[[], Awaitable[None]],
    ) -> AsyncGenerator[StreamEvent]:
        """Yield events, flushing buffered text if the provider goes quiet.

        Without this, text that arrived just before a pause would sit in the
        buffer until the next chunk. Waiting on a task (not wait_for on the
        generator) means a flush timeout never cancels the provider stream.
        """
        pending: asyncio.Task[StreamEvent] | None = None
        try:
            while True:
                if pending is None:
                    pending = asyncio.ensure_future(anext(events))
                timeout = None
                if buffer:
                    timeout = max(
                        0.0, self._config.flush_interval_seconds - (self._clock() - last_flush())
                    )
                done, _ = await asyncio.wait({pending}, timeout=timeout)
                if not done:
                    await flush()
                    continue
                task, pending = pending, None
                try:
                    event = task.result()
                except StopAsyncIteration:
                    return
                yield event
        finally:
            if pending is not None and not pending.done():
                pending.cancel()
                with contextlib.suppress(BaseException):
                    await pending
