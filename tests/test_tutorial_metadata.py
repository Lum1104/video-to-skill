from datetime import date, timedelta

import pytest
from pydantic import ValidationError

from video_to_skill.fast_models import Tutorial
from video_to_skill.tutorial_search import platforms, preference, rank_metadata


@pytest.mark.parametrize("system", ["Linux", "Ubuntu", "Debian", "Fedora", "Arch Linux"])
def test_linux_queries_recognize_distribution_names(system: str) -> None:
    assert platforms(f"OBS {system} noise filter") == ["Linux"]


@pytest.mark.parametrize(
    ("title", "tags", "description", "expected"),
    [
        ("OBS noise filter on Windows", ["macOS"], "Recorded on a MacBook", ["Windows"]),
        ("OBS noise filter", ["Linux"], "Other videos use Windows", ["Linux"]),
        ("OBS noise filter", [], "Demonstrated on Ubuntu", ["Linux"]),
        ("OBS noise filter on macOS Windows Linux", [], "", ["macOS", "Windows", "Linux"]),
        ("OBS noise filter", [], "", []),
    ],
)
def test_system_evidence_uses_title_then_tags_then_description(
    title: str, tags: list[str], description: str, expected: list[str]
) -> None:
    tutorial = rank_metadata(
        "OBS Linux noise filter",
        {
            "id": "abcdefghijk",
            "title": title,
            "tags": tags,
            "description": description,
            "duration": 120,
            "subtitles": {"en": [{"ext": "vtt"}]},
        },
        "en",
    )
    assert tutorial is not None
    assert tutorial.platforms == expected
    assert Tutorial.model_validate_json(tutorial.model_dump_json()) == tutorial
    if expected and "Linux" not in expected:
        assert preference("OBS Linux noise filter", tutorial) == -20
        assert "Warning: made for Windows, not Linux" in tutorial.reasons
    elif "Linux" in expected:
        assert preference("OBS Linux noise filter", tutorial) == 15
    else:
        assert "Operating system not stated" in tutorial.reasons


@pytest.mark.parametrize(("days", "bonus"), [(365, 15), (366, 10), (730, 10), (731, 0)])
def test_upload_age_boundaries(days: int, bonus: int) -> None:
    tutorial = Tutorial(
        video_id="abcdefghijk",
        title="OBS noise filter",
        creator="Instructor",
        duration=120,
        language="en",
        automatic=False,
        uploaded=(date.today() - timedelta(days=days)).isoformat(),
    )
    assert preference("OBS noise filter", tutorial) == bonus


def test_legacy_tutorial_serialization_preserves_missing_metadata() -> None:
    payload = {
        "video_id": "abcdefghijk",
        "title": "OBS noise filter",
        "creator": "Instructor",
        "duration": 120.0,
        "language": "en",
        "automatic": False,
        "chapters": [],
        "score": 0.0,
        "reasons": [],
    }
    assert Tutorial.model_validate(payload).model_dump(mode="json") == payload
    with pytest.raises(ValidationError):
        Tutorial.model_validate({**payload, "uploaded": "2026-02-30"})
