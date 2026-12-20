"""Curated model catalogue concepts (TDD §3, ADR-003).

Pydantic is allowed in the domain: it is plain data validation with no I/O,
and the same capability schema validates the YAML seed, the stored JSONB and,
in step 3.3, a user's requested parameters.
"""

import uuid
from dataclasses import dataclass
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, model_validator

from app.domain.providers import Provider


class ModelLifecycleStatus(StrEnum):
    ACTIVE = "active"  # selectable for new executions
    DEPRECATED = "deprecated"  # still selectable, with a warning (transition period)
    RETIRED = "retired"  # not selectable; history stays readable


class _Strict(BaseModel):
    # forbid: a typo such as "temprature" fails loudly instead of being ignored.
    model_config = ConfigDict(extra="forbid", frozen=True)


class FloatRange(_Strict):
    min: float
    max: float
    default: float | None = None

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.min > self.max:
            raise ValueError(f"min ({self.min}) must not exceed max ({self.max})")
        if self.default is not None and not self.min <= self.default <= self.max:
            raise ValueError(f"default ({self.default}) must be within [{self.min}, {self.max}]")
        return self


class IntRange(_Strict):
    min: int
    max: int
    default: int | None = None

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if not 1 <= self.min <= self.max:
            raise ValueError(f"need 1 <= min ({self.min}) <= max ({self.max})")
        if self.default is not None and not self.min <= self.default <= self.max:
            raise ValueError(f"default ({self.default}) must be within [{self.min}, {self.max}]")
        return self


class SupportedParameters(_Strict):
    """Generation parameters a model accepts. An absent parameter is *unsupported*.

    Ranges differ per provider (temperature is 0 to 2 at some, 0 to 1 at others), so
    they're stored per model, not hard-coded per provider.
    """

    temperature: FloatRange | None = None
    top_p: FloatRange | None = None
    max_output_tokens: IntRange | None = None


class ModelCapabilities(_Strict):
    streaming: bool
    system_prompt: bool
    parameters: SupportedParameters = SupportedParameters()


@dataclass(frozen=True, slots=True)
class CatalogueModel:
    id: uuid.UUID
    provider: Provider
    provider_model_id: str
    display_name: str
    description: str | None
    status: ModelLifecycleStatus
    context_window: int | None
    max_output_tokens: int | None
    capabilities: ModelCapabilities
