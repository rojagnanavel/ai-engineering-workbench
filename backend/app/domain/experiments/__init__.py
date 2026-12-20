"""Experiment, execution and model-run lifecycle (TDD §4, §7; ADR-013, ADR-014)."""

from collections.abc import Iterable
from enum import StrEnum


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
