"""Experiment, execution and model-run lifecycle (TDD §4, §7; ADR-013, ADR-014)."""

import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol


class ModelRunStatus(StrEnum):
    """The stable 5-state contract exposed to clients (TDD §7).

    QUEUED -> RUNNING -> COMPLETED | FAILED | CANCELLED. Terminal states never change.
    """

    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def is_terminal(self) -> bool:
        return self in _TERMINAL_RUN_STATES


_TERMINAL_RUN_STATES = frozenset(
    {ModelRunStatus.COMPLETED, ModelRunStatus.FAILED, ModelRunStatus.CANCELLED}
)


class ExecutionStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    PARTIALLY_FAILED = "partially_failed"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def is_terminal(self) -> bool:
        return self not in (ExecutionStatus.QUEUED, ExecutionStatus.RUNNING)


class EventType(StrEnum):
    """Persisted execution events (TDD §7). model_run.* events always name a run."""

    EXECUTION_ACCEPTED = "execution.accepted"
    EXECUTION_COMPLETED = "execution.completed"
    MODEL_RUN_QUEUED = "model_run.queued"
    MODEL_RUN_STARTED = "model_run.started"
    MODEL_RUN_DELTA = "model_run.delta"
    MODEL_RUN_COMPLETED = "model_run.completed"
    MODEL_RUN_FAILED = "model_run.failed"
    MODEL_RUN_CANCEL_REQUESTED = "model_run.cancel_requested"
    MODEL_RUN_CANCELLED = "model_run.cancelled"

    @property
    def is_model_run_event(self) -> bool:
        return self.value.startswith("model_run.")


def derive_execution_status(run_states: Iterable[ModelRunStatus]) -> ExecutionStatus:
    """The only way an execution's status is computed (ADR-013).

    executions.status is stored for fast history filtering, but always written
    from this function in the same transaction as the run change, so the stored
    value can't contradict the runs.
    """
    states = list(run_states)
    if not states:
        raise ValueError("an execution has at least one model run")
    if all(state is ModelRunStatus.QUEUED for state in states):
        return ExecutionStatus.QUEUED
    if not all(state.is_terminal for state in states):
        return ExecutionStatus.RUNNING
    # Everything is terminal from here on.
    if ModelRunStatus.CANCELLED in states:
        # Completed results are kept and still shown; the summary says the user stopped it.
        return ExecutionStatus.CANCELLED
    completed = states.count(ModelRunStatus.COMPLETED)
    if completed == len(states):
        return ExecutionStatus.COMPLETED
    if completed == 0:
        return ExecutionStatus.FAILED
    return ExecutionStatus.PARTIALLY_FAILED


# --- Experiment definition (the user's editable latest version) --------------------


@dataclass(frozen=True, slots=True)
class ModelSelection:
    """One selected model and its generation settings, in display order."""

    model_id: uuid.UUID
    settings: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ExperimentDraft:
    """What a user submits to save an experiment. Validated on construction.

    These are shape rules only. Rules that need the catalogue or settings (the
    model exists and isn't retired, the parameters fit its capabilities, at most
    N models) belong to the use case in step 3.3.
    """

    name: str
    prompt: str
    models: Sequence[ModelSelection]
    system_prompt: str | None = None

    def __post_init__(self) -> None:
        validate_name(self.name)
        if not self.prompt.strip():
            raise ValueError("prompt must not be empty")
        if not self.models:
            raise ValueError("select at least one model")
        ids = [selection.model_id for selection in self.models]
        if len(set(ids)) != len(ids):
            raise ValueError("each model can be selected only once")


@dataclass(frozen=True, slots=True)
class Experiment:
    id: uuid.UUID
    owner_id: uuid.UUID
    name: str
    prompt: str
    system_prompt: str | None
    models: tuple[ModelSelection, ...]
    created_at: datetime
    updated_at: datetime


NAME_MAX_LENGTH = 200


def validate_name(name: str) -> None:
    if not 1 <= len(name.strip()) <= NAME_MAX_LENGTH:
        raise ValueError(f"name must be 1 to {NAME_MAX_LENGTH} characters")


class UnknownModelError(Exception):
    """A selected model ID isn't in the catalogue."""


class ExperimentRepository(Protocol):
    """Experiments of ONE owner. The owner is fixed when the repository is created.

    There is deliberately no way to pass a different user ID per call: code that
    holds this repository can only ever see its owner's experiments. Another
    user's experiment behaves exactly like one that doesn't exist (None / False),
    so the API can return 404 without revealing that the ID is real.
    """

    async def add(self, draft: ExperimentDraft) -> Experiment: ...

    async def get(self, experiment_id: uuid.UUID) -> Experiment | None: ...

    async def list_recent(self, limit: int = 20) -> list[Experiment]: ...

    async def rename(self, experiment_id: uuid.UUID, name: str) -> Experiment | None: ...

    async def delete(self, experiment_id: uuid.UUID) -> bool: ...
