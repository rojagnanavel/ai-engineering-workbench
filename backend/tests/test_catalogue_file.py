"""Catalogue file validation: every mistake must fail before the database is touched."""

from pathlib import Path

import pytest
import yaml

from app.infrastructure.catalogue.file import CatalogueError, load_catalogue, parse_catalogue

REPO_CATALOGUE = Path(__file__).resolve().parents[1] / "catalogue" / "models.yaml"


def entry(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "provider": "mock",
        "provider_model_id": "m1",
        "display_name": "M1",
        "status": "active",
        "environments": ["development", "test"],
        "max_output_tokens": 100,
        "capabilities": {
            "streaming": True,
            "system_prompt": True,
            "parameters": {"max_output_tokens": {"min": 1, "max": 100}},
        },
    }
    return {**base, **overrides}


def doc(*models: dict[str, object], version: object = 1) -> str:
    return yaml.safe_dump({"version": version, "models": list(models)})


def test_committed_catalogue_is_valid() -> None:
    catalogue = load_catalogue(REPO_CATALOGUE)
    assert catalogue.models, "the committed catalogue must not be empty"


def test_committed_catalogue_mock_models_never_target_production() -> None:
    for model in load_catalogue(REPO_CATALOGUE).models:
        assert "production" not in model.environments


def test_valid_minimal_entry_parses() -> None:
    (model,) = parse_catalogue(doc(entry())).models
    assert model.provider_model_id == "m1"


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        ({"provider": "acme"}, "provider"),
        ({"status": "beta"}, "status"),
        ({"environments": []}, "environments"),
        ({"environments": ["production"]}, "mock models must not be available in production"),
        ({"environments": ["test", "test"]}, "duplicates"),
        ({"provider_model_id": "has space"}, "provider_model_id"),
        ({"max_output_tokens": 0}, "max_output_tokens"),
        ({"surprise": True}, "Extra inputs are not permitted"),
        ({"provider": "openai"}, "capabilities_verified_at"),
        (
            {
                "capabilities": {
                    "streaming": True,
                    "system_prompt": True,
                    "parameters": {"max_output_tokens": {"min": 1, "max": 500}},
                }
            },
            "exceeds the model's max_output_tokens",
        ),
        (
            {
                "capabilities": {
                    "streaming": True,
                    "system_prompt": True,
                    "parameters": {"temperature": {"min": 0, "max": 1, "default": 3}},
                }
            },
            "default",
        ),
        (
            {
                "capabilities": {
                    "streaming": True,
                    "system_prompt": True,
                    "parameters": {"temprature": {"min": 0, "max": 1}},
                }
            },
            "temprature",
        ),
    ],
)
def test_invalid_entries_are_rejected(bad: dict[str, object], message: str) -> None:
    with pytest.raises(CatalogueError, match=message):
        parse_catalogue(doc(entry(**bad)))


def test_error_names_the_offending_model() -> None:
    with pytest.raises(CatalogueError, match=r"models\[1\] \(m2\)\.status"):
        parse_catalogue(doc(entry(), entry(provider_model_id="m2", status="beta")))


def test_duplicate_models_are_rejected() -> None:
    with pytest.raises(CatalogueError, match="duplicate model mock/m1"):
        parse_catalogue(doc(entry(), entry()))


def test_same_model_id_under_another_provider_is_allowed() -> None:
    other = entry(provider="openai", capabilities_verified_at="2026-12-01", environments=["test"])
    assert len(parse_catalogue(doc(entry(), other)).models) == 2


def test_unknown_file_version_is_rejected() -> None:
    with pytest.raises(CatalogueError, match="version"):
        parse_catalogue(doc(entry(), version=2))


def test_python_object_tags_are_refused() -> None:
    # yaml.load would instantiate this; safe_load must refuse it.
    with pytest.raises(CatalogueError, match="invalid YAML"):
        parse_catalogue("version: 1\nmodels: !!python/object/apply:os.system ['echo pwned']\n")


def test_missing_file_is_a_clean_error(tmp_path: Path) -> None:
    with pytest.raises(CatalogueError, match="cannot read"):
        load_catalogue(tmp_path / "nope.yaml")
