"""Start an experiment: validate, then create everything in one transaction (ADR-010).

POST /api/v1/experiments with run=true creates the experiment, its first
execution, one queued model run per selected model, and the initial events,
then commits once. Workers can only see the runs after that commit, so a
half-created execution is never claimed.
"""

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from app.domain.catalogue import CatalogueModel, ModelLifecycleStatus
from app.domain.catalogue.validation import SelectionIssue, effective_settings, lifecycle_issue
from app.domain.experiments import (
    ExecutionStatus,
    ExperimentDraft,
    ExperimentRepository,
    ModelRunStatus,
    ModelSelection,
)
from app.domain.generation import GenerationSettings
from app.domain.providers import ConnectionStatus, Provider, display_name, requires_connection

# --- ports ---------------------------------------------------------------------


class CatalogueLookup(Protocol):
    async def get_many(self, model_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, CatalogueModel]: ...


@dataclass(frozen=True, slots=True)
class PlannedRun:
    position: int
    model: CatalogueModel
    settings: GenerationSettings


@dataclass(frozen=True, slots=True)
class RunSummary:
    id: uuid.UUID
    model_id: uuid.UUID
    position: int
    status: ModelRunStatus


@dataclass(frozen=True, slots=True)
class ExecutionSummary:
    id: uuid.UUID
    experiment_id: uuid.UUID
    experiment_name: str
    status: ExecutionStatus
    request_fingerprint: str
    runs: tuple[RunSummary, ...]


class ExecutionStore(Protocol):
    """Executions of one owner (constructed per owner, like ExperimentRepository)."""

    async def lock_idempotency_key(self, key: str) -> None:
        """Serialise requests that share this key until the transaction ends."""
        ...

    async def find_by_idempotency_key(self, key: str) -> ExecutionSummary | None: ...

    async def lock_and_count_active(self) -> int:
        """The owner's queued and running executions. Other starts by the same
        owner wait until this transaction ends, so the count can't go stale."""
        ...

    async def create(
        self,
        *,
        experiment_id: uuid.UUID,
        experiment_name: str,
        idempotency_key: str,
        request_fingerprint: str,
        prompt: str,
        system_prompt: str | None,
        runs: Sequence[PlannedRun],
    ) -> ExecutionSummary: ...


class Transaction(Protocol):
    async def commit(self) -> None: ...

    async def rollback(self) -> None: ...


# --- command, result and errors ------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RequestedModel:
    model_id: uuid.UUID
    settings: GenerationSettings = field(default_factory=GenerationSettings)


@dataclass(frozen=True, slots=True)
class StartExperiment:
    prompt: str
    models: Sequence[RequestedModel]
    # SHA-256 of the canonical request body (computed by the API layer).
    request_fingerprint: str
    name: str | None = None
    system_prompt: str | None = None
    run: bool = True
    idempotency_key: str | None = None


@dataclass(frozen=True, slots=True)
class Limits:
    max_models: int
    max_prompt_chars: int
    max_active_executions: int


@dataclass(frozen=True, slots=True)
class StartedExperiment:
    experiment_id: uuid.UUID
    experiment_name: str
    execution: ExecutionSummary | None
    warnings: list[SelectionIssue] = field(default_factory=list)
    replayed: bool = False  # True: an earlier identical request's result, returned again


class SelectionInvalidError(Exception):
    def __init__(self, issues: list[SelectionIssue]) -> None:
        super().__init__(f"{len(issues)} selection issue(s)")
        self.issues = issues


class IdempotencyKeyRequiredError(Exception):
    pass


class IdempotencyConflictError(Exception):
    """The key was already used for a *different* request (ADR-010: 409)."""


class TooManyActiveExecutionsError(Exception):
    def __init__(self, limit: int) -> None:
        super().__init__(f"{limit} executions already active")
        self.limit = limit


# --- the use case ---------------------------------------------------------------------


def default_name(prompt: str) -> str:
    one_line = " ".join(prompt.split())
    return one_line if len(one_line) <= 60 else one_line[:59].rstrip() + "…"


async def start_experiment(
    command: StartExperiment,
    *,
    experiments: ExperimentRepository,
    executions: ExecutionStore,
    catalogue: CatalogueLookup,
    transaction: Transaction,
    available_providers: frozenset[Provider],
    limits: Limits,
    connections: Mapping[Provider, ConnectionStatus] | None = None,
) -> StartedExperiment:
    """`connections`: the owner's provider connections and their status.

    Checked only when running (TDD §6 "account connection presence"): a draft
    can be saved before a key is connected.
    """
    if command.run:
        if not command.idempotency_key:
            raise IdempotencyKeyRequiredError()
        # Lock first, then look up: a double-click's second request waits here
        # until the first commits, then finds its execution. Without the lock both
        # would miss the lookup and race to insert.
        await executions.lock_idempotency_key(command.idempotency_key)
        existing = await executions.find_by_idempotency_key(command.idempotency_key)
        if existing is not None:
            await transaction.rollback()  # releases the lock; nothing was written
            if existing.request_fingerprint != command.request_fingerprint:
                raise IdempotencyConflictError()
            return StartedExperiment(
                experiment_id=existing.experiment_id,
                experiment_name=existing.experiment_name,
                execution=existing,
                replayed=True,
            )

    planned, warnings = await _plan_runs(
        command, catalogue, available_providers, limits, connections or {}
    )

    name = (
        command.name.strip()
        if command.name and command.name.strip()
        else default_name(command.prompt)
    )
    try:
        experiment = await experiments.add(
            ExperimentDraft(
                name=name,
                prompt=command.prompt,
                system_prompt=command.system_prompt,
                # ADR-011: the experiment's config holds the *effective* settings.
                models=[
                    ModelSelection(run.model.id, _settings_dict(run.settings)) for run in planned
                ],
            )
        )
    except ValueError as error:
        raise SelectionInvalidError([SelectionIssue(None, "invalid_request", str(error))]) from None

    execution = None
    if command.run and command.idempotency_key:  # key presence was checked above
        # After the replay check (a retry must get its result, not a refusal) and
        # last before inserting, so the owner's lock is held only briefly.
        if await executions.lock_and_count_active() >= limits.max_active_executions:
            await transaction.rollback()  # also undoes the experiment added above
            raise TooManyActiveExecutionsError(limits.max_active_executions)
        execution = await executions.create(
            experiment_id=experiment.id,
            experiment_name=experiment.name,
            idempotency_key=command.idempotency_key,
            request_fingerprint=command.request_fingerprint,
            prompt=command.prompt,
            system_prompt=command.system_prompt,
            runs=planned,
        )
    await transaction.commit()
    return StartedExperiment(experiment.id, experiment.name, execution, warnings)


async def _plan_runs(
    command: StartExperiment,
    catalogue: CatalogueLookup,
    available_providers: frozenset[Provider],
    limits: Limits,
    connections: Mapping[Provider, ConnectionStatus],
) -> tuple[list[PlannedRun], list[SelectionIssue]]:
    issues: list[SelectionIssue] = []
    warnings: list[SelectionIssue] = []

    if not command.prompt.strip():
        issues.append(
            SelectionIssue(None, "prompt_empty", "The prompt must not be empty.", "prompt")
        )
    if len(command.prompt) > limits.max_prompt_chars:
        issues.append(
            SelectionIssue(
                None,
                "prompt_too_long",
                f"The prompt may be at most {limits.max_prompt_chars} characters.",
                "prompt",
            )
        )
    if command.system_prompt and len(command.system_prompt) > limits.max_prompt_chars:
        issues.append(
            SelectionIssue(
                None,
                "system_prompt_too_long",
                f"The system prompt may be at most {limits.max_prompt_chars} characters.",
                "system_prompt",
            )
        )
    if not 1 <= len(command.models) <= limits.max_models:
        issues.append(
            SelectionIssue(
                None, "model_count", f"Select between 1 and {limits.max_models} models.", "models"
            )
        )
    ids = [requested.model_id for requested in command.models]
    if len(set(ids)) != len(ids):
        issues.append(
            SelectionIssue(
                None, "model_duplicate", "Each model can be selected only once.", "models"
            )
        )
    if issues:
        raise SelectionInvalidError(issues)

    found = await catalogue.get_many(ids)
    has_system_prompt = bool(command.system_prompt and command.system_prompt.strip())
    planned: list[PlannedRun] = []
    for position, requested in enumerate(command.models):
        model = found.get(requested.model_id)
        if model is None:
            issues.append(
                SelectionIssue(
                    requested.model_id, "model_unknown", "This model is not in the catalogue."
                )
            )
            continue
        if model.provider not in available_providers:
            issues.append(
                SelectionIssue(
                    model.id,
                    "provider_unavailable",
                    f"{model.display_name} can't be run on this server.",
                )
            )
            continue
        if (problem := lifecycle_issue(model)) is not None:
            issues.append(problem)
            continue
        if command.run and (problem := _connection_issue(model, connections)) is not None:
            issues.append(problem)
            continue
        if model.status is ModelLifecycleStatus.DEPRECATED:
            warnings.append(
                SelectionIssue(
                    model.id,
                    "model_deprecated",
                    f"{model.display_name} is deprecated and may be retired soon.",
                )
            )
        settings, setting_issues = effective_settings(
            model, requested.settings, has_system_prompt=has_system_prompt
        )
        issues.extend(setting_issues)
        planned.append(PlannedRun(position, model, settings))

    if issues:
        raise SelectionInvalidError(issues)
    return planned, warnings


def _connection_issue(
    model: CatalogueModel, connections: Mapping[Provider, ConnectionStatus]
) -> SelectionIssue | None:
    if not requires_connection(model.provider):
        return None
    status = connections.get(model.provider)
    provider = display_name(model.provider)
    if status is None:
        return SelectionIssue(
            model.id,
            "provider_not_connected",
            f"Connect your {provider} API key before running {model.display_name}.",
        )
    if status is ConnectionStatus.INVALID:
        return SelectionIssue(
            model.id,
            "provider_key_invalid",
            f"{provider} rejected your saved API key. Replace it before running "
            f"{model.display_name}.",
        )
    return None


def _settings_dict(settings: GenerationSettings) -> dict[str, float | int]:
    values = {
        "temperature": settings.temperature,
        "top_p": settings.top_p,
        "max_output_tokens": settings.max_output_tokens,
    }
    return {key: value for key, value in values.items() if value is not None}
