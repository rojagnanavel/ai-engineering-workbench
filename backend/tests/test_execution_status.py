"""derive_execution_status: the single writer of executions.status (ADR-013)."""

import itertools

import pytest

from app.domain.experiments import (
    EventType,
    ExecutionStatus,
    ModelRunStatus,
    derive_execution_status,
)

Q, R, C, F, X = (
    ModelRunStatus.QUEUED,
    ModelRunStatus.RUNNING,
    ModelRunStatus.COMPLETED,
    ModelRunStatus.FAILED,
    ModelRunStatus.CANCELLED,
)


@pytest.mark.parametrize(
    ("runs", "expected"),
    [
        ([Q, Q], ExecutionStatus.QUEUED),
        ([Q, R], ExecutionStatus.RUNNING),
        ([C, Q], ExecutionStatus.RUNNING),  # work remains, so still running
        ([C, R], ExecutionStatus.RUNNING),
        ([C, C], ExecutionStatus.COMPLETED),
        ([F, F], ExecutionStatus.FAILED),
        ([C, F], ExecutionStatus.PARTIALLY_FAILED),
        ([C, X], ExecutionStatus.CANCELLED),  # completed result kept, summary says cancelled
        ([F, X], ExecutionStatus.CANCELLED),
        ([C], ExecutionStatus.COMPLETED),
    ],
)
def test_examples(runs: list[ModelRunStatus], expected: ExecutionStatus) -> None:
    assert derive_execution_status(runs) is expected


def test_needs_at_least_one_run() -> None:
    with pytest.raises(ValueError, match="at least one"):
        derive_execution_status([])


@pytest.mark.parametrize("size", [1, 2, 3, 5])
def test_invariants_over_every_combination(size: int) -> None:
    # Exhaustive: every mix of run states for executions of 1, 2, 3 and 5 models.
    for runs in itertools.product(list(ModelRunStatus), repeat=size):
        status = derive_execution_status(runs)
        all_terminal = all(run.is_terminal for run in runs)
        assert status.is_terminal == all_terminal, runs
        if status is ExecutionStatus.COMPLETED:
            assert set(runs) == {C}
        if status is ExecutionStatus.PARTIALLY_FAILED:
            assert C in runs and F in runs and X not in runs
        if status is ExecutionStatus.FAILED:
            assert set(runs) == {F}


def test_order_of_runs_does_not_matter() -> None:
    for runs in itertools.product(list(ModelRunStatus), repeat=3):
        assert derive_execution_status(runs) is derive_execution_status(reversed(runs))


def test_event_types_classify_model_run_events() -> None:
    assert EventType.MODEL_RUN_DELTA.is_model_run_event
    assert not EventType.EXECUTION_ACCEPTED.is_model_run_event
