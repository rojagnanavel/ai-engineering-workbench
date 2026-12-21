import uuid

import pytest

from app.domain.catalogue import (
    CatalogueModel,
    FloatRange,
    IntRange,
    ModelCapabilities,
    ModelLifecycleStatus,
    SupportedParameters,
)
from app.domain.catalogue.validation import effective_settings, lifecycle_issue
from app.domain.generation import GenerationSettings
from app.domain.providers import Provider


def model(
    system_prompt: bool = True, status: ModelLifecycleStatus = ModelLifecycleStatus.ACTIVE
) -> CatalogueModel:
    return CatalogueModel(
        id=uuid.uuid4(),
        provider=Provider.MOCK,
        provider_model_id="m",
        display_name="Model M",
        description=None,
        status=status,
        context_window=1000,
        max_output_tokens=100,
        capabilities=ModelCapabilities(
            streaming=True,
            system_prompt=system_prompt,
            parameters=SupportedParameters(
                temperature=FloatRange(min=0, max=1, default=0.5),
                max_output_tokens=IntRange(min=1, max=100),  # no default
            ),
        ),
    )


def codes(issues: list) -> list[str]:  # type: ignore[type-arg]
    return [issue.code for issue in issues]


def test_defaults_are_filled_in_and_unset_stay_unset() -> None:
    settings, issues = effective_settings(model(), GenerationSettings(), has_system_prompt=False)
    assert issues == []
    # temperature has a catalogue default; max_output_tokens has none; top_p unsupported.
    assert settings == GenerationSettings(temperature=0.5, top_p=None, max_output_tokens=None)


def test_explicit_values_within_range_are_kept() -> None:
    settings, issues = effective_settings(
        model(), GenerationSettings(temperature=1.0, max_output_tokens=100), has_system_prompt=False
    )
    assert issues == []
    assert settings.temperature == 1.0 and settings.max_output_tokens == 100


@pytest.mark.parametrize(
    ("requested", "code", "field"),
    [
        (GenerationSettings(top_p=0.9), "parameter_unsupported", "top_p"),
        (GenerationSettings(temperature=1.5), "parameter_out_of_range", "temperature"),
        (GenerationSettings(temperature=-0.1), "parameter_out_of_range", "temperature"),
        (GenerationSettings(max_output_tokens=0), "parameter_out_of_range", "max_output_tokens"),
        (GenerationSettings(max_output_tokens=2.5), "parameter_invalid", "max_output_tokens"),  # type: ignore[arg-type]
    ],
)
def test_bad_settings(requested: GenerationSettings, code: str, field: str) -> None:
    _, issues = effective_settings(model(), requested, has_system_prompt=False)
    assert [(i.code, i.field) for i in issues] == [(code, field)]


def test_system_prompt_needs_model_support() -> None:
    _, issues = effective_settings(
        model(system_prompt=False), GenerationSettings(), has_system_prompt=True
    )
    assert codes(issues) == ["system_prompt_unsupported"]


def test_all_problems_are_reported_together() -> None:
    _, issues = effective_settings(
        model(system_prompt=False),
        GenerationSettings(temperature=9, top_p=0.5),
        has_system_prompt=True,
    )
    assert sorted(codes(issues)) == [
        "parameter_out_of_range",
        "parameter_unsupported",
        "system_prompt_unsupported",
    ]


def test_lifecycle() -> None:
    assert lifecycle_issue(model(status=ModelLifecycleStatus.RETIRED)) is not None
    assert lifecycle_issue(model(status=ModelLifecycleStatus.DEPRECATED)) is None
