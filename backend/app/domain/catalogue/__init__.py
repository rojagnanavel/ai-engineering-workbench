"""Curated model catalogue concepts (TDD §3, ADR-003)."""

from enum import StrEnum


class ModelLifecycleStatus(StrEnum):
    ACTIVE = "active"  # selectable for new executions
    DEPRECATED = "deprecated"  # still selectable, with a warning (transition period)
    RETIRED = "retired"  # not selectable; history stays readable
