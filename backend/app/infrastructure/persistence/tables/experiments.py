"""Experiments, executions, model runs and events (TDD §4, §5; ADR-010, ADR-013, ADR-014).

Ownership chain: users -> experiments -> executions -> model_runs / execution_events.
Composite foreign keys make the chain impossible to break: an execution's user_id
must be its experiment's owner, and an event's model run must belong to the same
execution. The database refuses cross-user or cross-execution links outright.

Deleting an experiment removes everything under it (CASCADE). Models are never
deleted (they're retired), so references to them are RESTRICT.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.domain.experiments import EventType, ExecutionStatus, ModelRunStatus
from app.domain.providers import Provider
from app.infrastructure.persistence.base import Base
from app.infrastructure.persistence.columns import created_at, enum_check, updated_at, uuid_pk

_EMPTY_JSON = text("'{}'::jsonb")
_TERMINAL_EXECUTION = "status IN ('completed', 'partially_failed', 'failed', 'cancelled')"
_TERMINAL_RUN = "status IN ('completed', 'failed', 'cancelled')"


class ExperimentRow(Base):
    """The user's editable definition: name, prompts and selected models (latest config)."""

    __tablename__ = "experiments"
    # Server-generated values (id, timestamps) come back in the INSERT/UPDATE's
    # RETURNING clause, so no follow-up SELECT is needed to read them.
    __mapper_args__ = {"eager_defaults": True}  # noqa: RUF012  (SQLAlchemy's declared type)
    __table_args__ = (
        # Target of executions' composite FK (id, user_id): proves ownership in the schema.
        UniqueConstraint("id", "user_id", name="uq_experiments_id_user_id"),
        CheckConstraint("length(name) BETWEEN 1 AND 200", name="name_length"),
        CheckConstraint("length(prompt) > 0", name="prompt_not_empty"),
        # History list: "my experiments, most recently changed first".
        Index("ix_experiments_user_updated", "user_id", text("updated_at DESC")),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    prompt: Mapped[str] = mapped_column(Text, nullable=False)
    system_prompt: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = created_at()
    updated_at: Mapped[datetime] = updated_at()


class ExperimentModelConfigRow(Base):
    """One selected model in an experiment's latest config, with its settings."""

    __tablename__ = "experiment_model_configs"
    __table_args__ = (
        UniqueConstraint("experiment_id", "model_id", name="uq_experiment_model_configs_model"),
        # Stable column order in the comparison UI.
        UniqueConstraint("experiment_id", "position", name="uq_experiment_model_configs_position"),
        CheckConstraint("position >= 0", name="position_non_negative"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    experiment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("experiments.id", ondelete="CASCADE"), nullable=False
    )
    model_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("models.id", ondelete="RESTRICT"), nullable=False
    )
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    # Validated against the model's capability schema by the application (step 3.3).
    settings: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=_EMPTY_JSON
    )


class ExecutionRow(Base):
    """One attempt to run an experiment. Its inputs are an immutable snapshot."""

    __tablename__ = "executions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["experiment_id", "user_id"],
            ["experiments.id", "experiments.user_id"],
            name="fk_executions_experiment_owner",
            ondelete="CASCADE",
        ),
        # ADR-010: a retried "Run" click with the same key finds the original execution.
        UniqueConstraint("user_id", "idempotency_key", name="uq_executions_user_idempotency_key"),
        enum_check("status", ExecutionStatus, "status_valid"),
        CheckConstraint("event_seq >= 0", name="event_seq_non_negative"),
        CheckConstraint("length(idempotency_key) BETWEEN 1 AND 255", name="idempotency_key_length"),
        CheckConstraint("length(request_fingerprint) = 64", name="request_fingerprint_sha256"),
        CheckConstraint(
            f"({_TERMINAL_EXECUTION}) = (completed_at IS NOT NULL)", name="completed_iff_terminal"
        ),
        CheckConstraint("status <> 'running' OR started_at IS NOT NULL", name="running_has_start"),
        CheckConstraint("completed_at >= started_at", name="completes_after_start"),
        # An experiment's run history, newest first.
        Index("ix_executions_experiment_created", "experiment_id", text("created_at DESC")),
        # FR-13: history filtered by status (ADR-013).
        Index("ix_executions_user_status_created", "user_id", "status", text("created_at DESC")),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    experiment_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    # Denormalised owner: scopes idempotency keys per user and is proven equal to
    # the experiment's owner by fk_executions_experiment_owner.
    user_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    # Lineage for reruns (ADR-011). Same experiment by construction; SET NULL only
    # matters if a single execution is ever deleted on its own.
    source_execution_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("executions.id", ondelete="SET NULL")
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    # ADR-014: per-execution event counter. Incrementing it serialises event writers
    # for this execution, so sequences are gap-free in commit order.
    event_seq: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    # SHA-256 of the canonical request body: same key + different body -> 409 (ADR-010).
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_snapshot: Mapped[str] = mapped_column(Text, nullable=False)
    system_prompt_snapshot: Mapped[str | None] = mapped_column(Text)
    # Everything else the attempt used (models, settings, catalogue metadata), as it was then.
    config_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = created_at()
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ModelRunRow(Base):
    """One model's independent call within an execution: state, lease, output, metrics."""

    __tablename__ = "model_runs"
    __table_args__ = (
        # Target of execution_events' composite FK: an event's run is in the same execution.
        UniqueConstraint("id", "execution_id", name="uq_model_runs_id_execution_id"),
        UniqueConstraint("execution_id", "model_id", name="uq_model_runs_execution_model"),
        UniqueConstraint("execution_id", "position", name="uq_model_runs_execution_position"),
        enum_check("status", ModelRunStatus, "status_valid"),
        enum_check("provider", Provider, "provider_valid"),
        CheckConstraint("position >= 0", name="position_non_negative"),
        CheckConstraint("attempt_count >= 0", name="attempt_count_non_negative"),
        # Unknown usage stays NULL, never 0 (TDD §5).
        CheckConstraint("input_tokens >= 0", name="input_tokens_non_negative"),
        CheckConstraint("output_tokens >= 0", name="output_tokens_non_negative"),
        CheckConstraint("time_to_first_token_ms >= 0", name="ttft_non_negative"),
        CheckConstraint("duration_ms >= 0", name="duration_non_negative"),
        CheckConstraint(
            f"({_TERMINAL_RUN}) = (completed_at IS NOT NULL)", name="completed_iff_terminal"
        ),
        CheckConstraint(
            "status <> 'running' OR (started_at IS NOT NULL AND lease_expires_at IS NOT NULL)",
            name="running_has_lease",
        ),
        CheckConstraint("status <> 'completed' OR output IS NOT NULL", name="completed_has_output"),
        CheckConstraint("status <> 'failed' OR error_code IS NOT NULL", name="failed_has_error"),
        CheckConstraint("completed_at >= started_at", name="completes_after_start"),
        # TDD §5 index: an execution's runs by state.
        Index("ix_model_runs_execution_status", "execution_id", "status"),
        # Worker claim queue (step 3.4): oldest queued first. Partial, so it only
        # holds the few rows waiting right now, not every run ever made.
        Index(
            "ix_model_runs_queued",
            "created_at",
            "id",
            postgresql_where=text("status = 'queued'"),
        ),
        # Reaper: running runs whose lease has expired (ADR-014).
        Index(
            "ix_model_runs_running_lease",
            "lease_expires_at",
            postgresql_where=text("status = 'running'"),
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    execution_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("executions.id", ondelete="CASCADE"), nullable=False
    )
    model_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("models.id", ondelete="RESTRICT"), nullable=False
    )
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    # Identity snapshot: what was actually called, even if the catalogue changes later.
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    provider_model_id: Mapped[str] = mapped_column(String(255), nullable=False)
    model_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    settings_snapshot: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=_EMPTY_JSON
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    # Lease (step 3.4): which worker holds the run, and until when.
    lease_owner: Mapped[str | None] = mapped_column(String(255))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    # ADR-014: committed *before* the provider call. NULL means "never reached the
    # provider", so the reaper may safely requeue; otherwise it must not resubmit.
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    output: Mapped[str | None] = mapped_column(Text)
    finish_reason: Mapped[str | None] = mapped_column(String(64))
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    time_to_first_token_ms: Mapped[int | None] = mapped_column(Integer)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    # Normalised error (code for filtering; details already redacted) when FAILED.
    error_code: Mapped[str | None] = mapped_column(String(64))
    error: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = created_at()
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = updated_at()


class ExecutionEventRow(Base):
    """An ordered, replayable progress event (TDD §7, ADR-009, ADR-014).

    Primary key (execution_id, sequence): the sequence is the SSE event ID, and
    "events after N for this execution" is a range scan on the primary key.
    """

    __tablename__ = "execution_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["model_run_id", "execution_id"],
            ["model_runs.id", "model_runs.execution_id"],
            name="fk_execution_events_model_run_same_execution",
            ondelete="CASCADE",
        ),
        enum_check("event_type", EventType, "event_type_valid"),
        CheckConstraint("sequence > 0", name="sequence_positive"),
        CheckConstraint(
            "(event_type LIKE 'model_run.%') = (model_run_id IS NOT NULL)",
            name="model_run_events_name_a_run",
        ),
    )

    execution_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("executions.id", ondelete="CASCADE"), primary_key=True
    )
    sequence: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    model_run_id: Mapped[uuid.UUID | None] = mapped_column()
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=_EMPTY_JSON
    )
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
