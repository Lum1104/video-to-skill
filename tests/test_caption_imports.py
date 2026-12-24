from pathlib import Path

import pytest

from video_to_skill.errors import ProcessingError
from video_to_skill.fast_learn import FastLearner
from video_to_skill.fast_models import Claim, Draft, Step, Tutorial
from video_to_skill.fast_store import FastStore
from video_to_skill.tutorial_search import TutorialSearch, parse_transcript


@pytest.mark.parametrize(
    "content",
    [
        "0:10 Select File\n0:05 Open New",
        "0:00 Select File\n0:00 Open New",
        "0:30 Select File",
        "0:60:00 Select File",
        "No timestamped operation",
        "0:00 " + "x" * (2 * 1024 * 1024),
    ],
)
def test_transcript_rejects_invalid_input(content: str) -> None:
    with pytest.raises(ProcessingError):
        parse_transcript(content, 30)


@pytest.mark.parametrize(
    "content",
    [
        "0:00\n0 Sekunden\nSelect File\n0:12 Open New",
        "0:00 Select File\n0:12\n12 seconds\nOpen New",
        "\ufeffWEBVTT\n\n00:00:00.000 --> 00:00:12.000\nSelect File\n\n"
        "00:00:12.000 --> 00:00:30.000\nOpen New\n",
    ],
)
def test_transcript_formats_keep_timestamps_and_text(content: str) -> None:
    cues = parse_transcript(content, 30)
    assert [(cue.start, cue.end, cue.text) for cue in cues] == [
        (0, 12, "Select File"),
        (12, 30, "Open New"),
    ]


@pytest.mark.parametrize("speech", ["9 seconds", "1 Minute, 6 Sekunden"])
def test_transcript_keeps_time_phrases_that_are_not_timestamp_labels(speech: str) -> None:
    cues = parse_transcript(f"0:00\n{speech}\n0:12 Select File", 30)
    assert [(cue.start, cue.end, cue.text) for cue in cues] == [
        (0, 12, speech),
        (12, 30, "Select File"),
    ]


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Open File", "Open File Explorer"),
        ("Open File Explorer", "Open File"),
        ("Select File", "Select File"),
        ("Open the File menu", "File menu contains New"),
    ],
)
def test_plain_transcript_preserves_neighboring_steps(first: str, second: str) -> None:
    cues = parse_transcript(f"0:00 {first}\n0:05 {second}", 10)
    assert [(cue.start, cue.end, cue.text) for cue in cues] == [
        (0, 5, first),
        (5, 10, second),
    ]


@pytest.mark.parametrize("text", ["Select File --> New", "Insert <div> and </div>"])
def test_plain_transcript_preserves_literal_text(text: str) -> None:
    cues = parse_transcript(f"0:00 {text}", 10)
    assert [(cue.start, cue.end, cue.text) for cue in cues] == [(0, 10, text)]


@pytest.mark.parametrize(
    ("timestamp", "label", "start"),
    [
        ("0:09", "9 seconds", 9),
        ("1:06", "1 Minute, 6 Sekunden", 66),
        ("1:01:06", "1 hour, 1 minute, 6 seconds", 3666),
    ],
)
def test_transcript_removes_matching_timestamp_labels(
    timestamp: str, label: str, start: int
) -> None:
    cues = parse_transcript(f"{timestamp}\n{label}\nSelect File", start + 12)
    assert [(cue.start, cue.end, cue.text) for cue in cues] == [(start, start + 12, "Select File")]


@pytest.mark.parametrize("ready", [False, True])
def test_corrected_import_updates_existing_requests_without_network(
    tmp_path: Path, ready: bool
) -> None:
    store = FastStore(tmp_path / "cache")
    tutorial = Tutorial(
        video_id="abcdefghijk",
        title="OBS noise filter",
        creator="Instructor",
        duration=30,
        language="en-US",
        automatic=False,
    )
    query = "OBS noise filter"
    searcher = TutorialSearch(store)
    original_cues = searcher.cache_imported_captions(tutorial, "0:00 Select the old filter")
    learner = FastLearner(store)
    pending = learner.compile(query, tutorial, original_cues, None, mode="pending")
    original = pending
    if ready:
        original = learner.refine(
            pending.id,
            Draft(
                steps=[
                    Step(
                        action=Claim(
                            text="Select the old filter",
                            cue_id="cue-1",
                            quote="Select the old filter",
                        )
                    )
                ]
            ),
        )
    request_keys = [
        learner.request_key(query, "auto", tutorial.url),
        learner.request_key(query, "en", tutorial.url),
        learner.request_key(query, "en-US", None),
    ]
    for index, request in enumerate(request_keys):
        store.write("requests", request, {"lesson_id": pending.id if index == 0 else original.id})

    corrected = "0:00 Select the noise suppression filter\n0:12 Set the strength"
    corrected_cues = searcher.cache_imported_captions(tutorial, corrected)
    resumed = FastLearner(FastStore(store.root))
    updated, hit = resumed.learn(query, url=tutorial.url)

    assert not hit
    assert updated.id != original.id
    assert not updated.ready
    assert updated.cues == corrected_cues
    assert resumed.response(updated, cache_hit=hit)["status"] == "actions-required"
    assert store.lesson(original.id) == original
    for request in request_keys:
        assert store.read("requests", request)["lesson_id"] == updated.id
    assert resumed.search.captions(tutorial, refresh=True) == corrected_cues

    searcher.cache_imported_captions(tutorial, corrected)
    repeated, repeated_hit = FastLearner(FastStore(store.root)).learn(query, url=tutorial.url)
    assert repeated_hit
    assert repeated.id == updated.id
