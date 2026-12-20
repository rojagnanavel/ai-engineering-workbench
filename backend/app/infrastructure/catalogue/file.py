"""The catalogue seed file format and its validation.

Everything that can be checked without a database is checked here, before the
seed opens a transaction, so a bad edit fails with a readable message instead
of a half-applied catalogue.
"""

from datetime import date
from pathlib import Path
from typing import Annotated, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.core.config import AppEnv
from app.domain.catalogue import ModelCapabilities, ModelLifecycleStatus
from app.domain.providers import Provider

ModelKey = tuple[Provider, str]


class CatalogueError(Exception):
    """The catalogue file is unreadable or invalid. The message is safe to print."""


class CatalogueEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: Provider
    # Exactly what the provider API expects; also part of the model's permanent identity.
    provider_model_id: Annotated[
        str, Field(min_length=1, max_length=255, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/@-]*$")
    ]
    display_name: Annotated[str, Field(min_length=1, max_length=255)]
    description: str | None = None
    status: ModelLifecycleStatus
    environments: Annotated[list[AppEnv], Field(min_length=1)]
    context_window: Annotated[int, Field(gt=0)] | None = None
    max_output_tokens: Annotated[int, Field(gt=0)] | None = None
    capabilities: ModelCapabilities
    capabilities_verified_at: date | None = None

    @property
    def key(self) -> ModelKey:
        return (self.provider, self.provider_model_id)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if len(set(self.environments)) != len(self.environments):
            raise ValueError("environments has duplicates")
        if self.provider is Provider.MOCK and AppEnv.PRODUCTION in self.environments:
            raise ValueError("mock models must not be available in production")
        if self.provider is not Provider.MOCK and self.capabilities_verified_at is None:
            raise ValueError("real-provider models need capabilities_verified_at")
        limit = self.capabilities.parameters.max_output_tokens
        if limit and self.max_output_tokens and limit.max > self.max_output_tokens:
            raise ValueError(
                f"parameters.max_output_tokens.max ({limit.max}) exceeds the model's "
                f"max_output_tokens ({self.max_output_tokens})"
            )
        return self


class CatalogueFile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    # Bumped only if the file format changes incompatibly; the loader then knows
    # which shape it is reading.
    version: Literal[1]
    models: list[CatalogueEntry]

    @model_validator(mode="after")
    def _unique(self) -> Self:
        seen: set[ModelKey] = set()
        for entry in self.models:
            if entry.key in seen:
                raise ValueError(f"duplicate model {entry.provider}/{entry.provider_model_id}")
            seen.add(entry.key)
        return self


def parse_catalogue(text: str) -> CatalogueFile:
    try:
        # safe_load, never yaml.load: full YAML can construct arbitrary Python
        # objects (a code-execution risk). safe_load only builds plain data.
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise CatalogueError(f"invalid YAML: {exc}") from None
    try:
        return CatalogueFile.model_validate(data)
    except ValidationError as exc:
        raise CatalogueError(_format(exc, data)) from None


def load_catalogue(path: Path) -> CatalogueFile:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise CatalogueError(f"cannot read {path}: {exc.strerror}") from None
    return parse_catalogue(text)


def _format(exc: ValidationError, data: object) -> str:
    """Point at the offending model by name, not just by list index."""
    lines = []
    for error in exc.errors(include_input=False, include_url=False):
        loc = list(error["loc"])
        where = ".".join(str(part) for part in loc) or "<file>"
        if len(loc) >= 2 and loc[0] == "models" and isinstance(loc[1], int):
            try:
                model_id = data["models"][loc[1]]["provider_model_id"]  # type: ignore[index]
                where = f"models[{loc[1]}] ({model_id})" + "".join(f".{p}" for p in loc[2:])
            except (KeyError, IndexError, TypeError):
                pass
        lines.append(f"  {where}: {error['msg']}")
    return "catalogue validation failed:\n" + "\n".join(lines)
