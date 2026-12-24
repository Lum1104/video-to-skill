import time
from pathlib import Path
from threading import Lock
from typing import Any

import pytest

from video_to_skill.errors import RateLimitedError
from video_to_skill.fast_models import Tutorial
from video_to_skill.fast_store import FastStore
from video_to_skill.tutorial_search import TutorialSearch, inspect_candidates, rank_metadata


def test_metadata_rate_limit_stops_queued_inspections() -> None:
    inspected: list[int] = []
    lock = Lock()

    def inspect(entry: dict[str, Any]) -> Tutorial | None:
        with lock:
            inspected.append(entry["index"])
        raise RateLimitedError("HTTP 429")

    with pytest.raises(RateLimitedError, match="HTTP 429"):
        inspect_candidates([{"index": index} for index in range(8)], inspect)

    assert 1 <= len(inspected) <= 2
    assert all(index < 2 for index in inspected)


def test_metadata_inspections_keep_usable_candidates() -> None:
    entries = [
        {
            "id": f"video{index:06d}",
            "title": "OBS noise filter",
            "duration": duration,
            "subtitles": {"en": [{"ext": "vtt"}]},
        }
        for index, duration in enumerate([120, 0, 240])
    ]

    def inspect(entry: dict[str, Any]) -> Tutorial | None:
        return rank_metadata("OBS noise filter", entry, "en")

    tutorials = inspect_candidates(entries, inspect)
    assert {tutorial.video_id for tutorial in tutorials} == {"video000000", "video000002"}


def test_existing_search_cache_obeys_result_cap(tmp_path: Path) -> None:
    store = FastStore(tmp_path / "cache")
    tutorials = [
        Tutorial(
            video_id=f"video{index:06d}",
            title="OBS noise filter",
            creator="Instructor",
            duration=120,
            language="en",
            automatic=False,
        )
        for index in range(5)
    ]
    store.write(
        "search",
        store.key(["obs noise filter", "auto", 5]),
        {"created_at": time.time(), "tutorials": [item.model_dump() for item in tutorials]},
    )
    searcher = TutorialSearch(FastStore(store.root))
    results, hit = searcher.search("OBS noise filter", limit=5)
    assert hit
    assert results == tutorials[:3]
    assert searcher.warnings == []
