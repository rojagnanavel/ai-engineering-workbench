import uuid

import pytest

from app.domain.experiments import ExperimentDraft, ModelSelection

A, B = ModelSelection(uuid.uuid4()), ModelSelection(uuid.uuid4())


def test_valid_draft() -> None:
    draft = ExperimentDraft(name="Compare", prompt="Hi", models=[A, B])
    assert draft.models == [A, B]


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"name": "   "}, "name must be"),
        ({"name": "x" * 201}, "name must be"),
        ({"prompt": " \n"}, "prompt must not be empty"),
        ({"models": []}, "at least one model"),
        ({"models": [A, A]}, "only once"),
    ],
)
def test_invalid_drafts(kwargs: dict[str, object], message: str) -> None:
    values: dict[str, object] = {"name": "Compare", "prompt": "Hi", "models": [A], **kwargs}
    with pytest.raises(ValueError, match=message):
        ExperimentDraft(**values)  # type: ignore[arg-type]
