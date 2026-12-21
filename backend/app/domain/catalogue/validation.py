"""Check a user's model selection against the curated catalogue (FR-04, FR-05).

Pure functions, so every rule is unit-testable without a database. The catalogue
is authoritative (TDD §3): an unknown or unsupported capability is treated
conservatively, so a parameter the model doesn't declare is rejected, never forwarded.
"""

import uuid
from dataclasses import dataclass, fields

from app.domain.catalogue import CatalogueModel, FloatRange, IntRange, ModelLifecycleStatus
from app.domain.generation import GenerationSettings


@dataclass(frozen=True, slots=True)
class SelectionIssue:
    model_id: uuid.UUID | None
    code: str  # stable, e.g. "parameter_unsupported"; clients may branch on it
    message: str
    field: str | None = None

    def to_dict(self) -> dict[str, str | None]:
        return {
            "model_id": str(self.model_id) if self.model_id else None,
            "code": self.code,
            "field": self.field,
            "message": self.message,
        }


def effective_settings(
    model: CatalogueModel,
    requested: GenerationSettings,
    *,
    has_system_prompt: bool,
) -> tuple[GenerationSettings, list[SelectionIssue]]:
    """Validate one model's requested settings and fill in catalogue defaults.

    Defaults are made explicit here rather than left to the provider. The snapshot
    then records exactly what was sent, and a rerun sends the same values even if
    a provider later changes its own defaults (reproducibility NFR).
    """
    issues: list[SelectionIssue] = []
    supported = model.capabilities.parameters
    values: dict[str, float | int | None] = {}

    if has_system_prompt and not model.capabilities.system_prompt:
        issues.append(
            SelectionIssue(
                model.id,
                "system_prompt_unsupported",
                f"{model.display_name} does not accept a system prompt.",
                "system_prompt",
            )
        )

    for item in fields(GenerationSettings):
        name = item.name
        value = getattr(requested, name)
        allowed: FloatRange | IntRange | None = getattr(supported, name)
        if allowed is None:
            if value is not None:
                issues.append(
                    SelectionIssue(
                        model.id,
                        "parameter_unsupported",
                        f"{model.display_name} does not support {name}.",
                        name,
                    )
                )
            values[name] = None
            continue
        if value is None:
            values[name] = allowed.default
            continue
        if isinstance(allowed, IntRange) and (
            isinstance(value, bool) or not isinstance(value, int)
        ):
            issues.append(
                SelectionIssue(
                    model.id, "parameter_invalid", f"{name} must be a whole number.", name
                )
            )
        elif not allowed.min <= value <= allowed.max:
            issues.append(
                SelectionIssue(
                    model.id,
                    "parameter_out_of_range",
                    f"{name} must be between {allowed.min} and {allowed.max} "
                    f"for {model.display_name}.",
                    name,
                )
            )
        values[name] = value

    return GenerationSettings(**values), issues  # type: ignore[arg-type]


def lifecycle_issue(model: CatalogueModel) -> SelectionIssue | None:
    if model.status is ModelLifecycleStatus.RETIRED:
        return SelectionIssue(
            model.id, "model_retired", f"{model.display_name} is retired and can't be run."
        )
    return None
