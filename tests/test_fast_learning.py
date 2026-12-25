import asyncio
import html
import json
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import frontmatter
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from PIL import Image
from pydantic import ValidationError
from typer.testing import CliRunner

from video_to_skill.cli import app
from video_to_skill.errors import ProcessingError, RateLimitedError
from video_to_skill.fast_helper import install_helper_skill, uninstall_helper_skill
from video_to_skill.fast_learn import FastLearner, select_evidence
from video_to_skill.fast_models import (
    Claim,
    Cue,
    Draft,
    Lesson,
    OperationResult,
    Step,
    Tutorial,
    clean_text,
    normalize_query,
    youtube_url,
)
from video_to_skill.fast_output import (
    action_heading,
    capture_frame,
    capture_frames,
    keycaps,
    markdown,
    render_hud,
    save_skill,
    show_hud,
)
from video_to_skill.fast_store import FastStore
from video_to_skill.tutorial_search import (
    TutorialSearch,
    candidate_result,
    caption_score,
    caption_url,
    parse_transcript,
    parse_vtt,
    rank_metadata,
)
from video_to_skill.validation import validate_skill


@pytest.mark.parametrize(
    "value",
    ["cTrL + SHIFT + b", "Control plus B", "shift and a", "Alt-Enter", "command shift s", "F12"],
)
def test_written_shortcut_variants_preserve_source(
    value: str, store: FastStore, tutorial: Tutorial
) -> None:
    cue = Cue(id="cue-1", start=0, end=1, text=f"Press {value} now")
    action = Claim(text=cue.text, cue_id=cue.id, quote=cue.text)
    draft = Draft(
        steps=[Step(action=action, shortcut=Claim(text=value, cue_id=cue.id, quote=cue.text))]
    )
    lesson = FastLearner(store).compile("Blender operation", tutorial, [cue], draft)
    assert value in markdown(lesson)


@pytest.mark.parametrize(
    "target",
    [
        "https://localhost/video",
        "http://127.0.0.1/",
        "https://example.org/video",
        "ytsearch9:test",
        "--exec=anything",
    ],
)
def test_acquisition_refuses_non_youtube_targets(target: str) -> None:
    from video_to_skill.tutorial_search import ytdlp

    with pytest.raises(ProcessingError):
        ytdlp(["--skip-download", "--", target])


CAPTIONS = """WEBVTT

00:00:00.100 --> 00:00:01.000
Open the File menu and select New.

00:00:01.000 --> 00:00:02.000
Press Ctrl+S to save the Blender glass scene.

00:00:02.000 --> 00:00:03.000
You should see the saved scene. Undo with Ctrl+Z if the result is wrong.

00:00:03.000 --> 00:00:04.000
Set glass roughness to 0.1 in the Properties panel.
"""


@pytest.fixture
def tutorial() -> Tutorial:
    return Tutorial(
        video_id="aqz-KE-bpKQ",
        title="Blender 4.3 glass material tutorial",
        creator="Test fixture",
        duration=60,
        language="en",
        automatic=False,
    )


@pytest.fixture
def store(tmp_path: Path) -> FastStore:
    return FastStore(tmp_path / "fast")


@pytest.fixture
def authored_draft(tutorial: Tutorial) -> Draft:
    cues = parse_vtt(CAPTIONS, tutorial.duration)
    return Draft(
        steps=[
            Step(
                action=Claim(
                    text="Create a new file from the File menu.", cue_id="cue-1", quote=cues[0].text
                ),
                menu=Claim(text="File", cue_id="cue-1", quote=cues[0].text),
            ),
            Step(
                action=Claim(
                    text="Save the Blender glass scene.", cue_id="cue-2", quote=cues[1].text
                ),
                shortcut=Claim(text="Ctrl+S", cue_id="cue-2", quote=cues[1].text),
                verify=Claim(
                    text="Check that the scene was saved.", cue_id="cue-3", quote=cues[2].text
                ),
                recover=Claim(
                    text="Undo if the result is wrong.", cue_id="cue-3", quote=cues[2].text
                ),
            ),
        ],
        limitations=[
            "Confirm the application version and active scene before applying these steps."
        ],
    )


@pytest.fixture
def lesson(store: FastStore, tutorial: Tutorial, authored_draft: Draft) -> Lesson:
    cues = parse_vtt(CAPTIONS, tutorial.duration)
    return FastLearner(store).compile("Blender 4.3 glass", tutorial, cues, authored_draft)


def test_caption_library_preserves_fractional_timestamps_and_rolling_text() -> None:
    cues = parse_vtt(CAPTIONS, 60)
    assert cues[0].start == 0.1
    assert cues[1].text.startswith("Press Ctrl+S")
    rolling = "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nPress\n\n00:00:00.500 --> 00:00:02.000\nPress Ctrl+S\n"
    merged = parse_vtt(rolling, 5)
    assert len(merged) == 1
    assert (merged[0].start, merged[0].end, merged[0].text) == (0, 2, "Press Ctrl+S")


@pytest.mark.parametrize(
    "content,duration", [("WEBVTT\n", 60), (CAPTIONS, 1), ("x" * (2 * 1024 * 1024 + 1), 60)]
)
def test_caption_bounds(content: str, duration: float) -> None:
    with pytest.raises(ProcessingError):
        parse_vtt(content, duration)


def test_final_caption_display_padding_stays_inside_video() -> None:
    cues = parse_vtt("WEBVTT\n\n00:00:08.000 --> 00:00:12.000\nPress Ctrl+S\n", 10)
    assert cues[0].start == 8 and cues[0].end == 10


def test_rolling_captions_join_only_exact_overlapping_words() -> None:
    cues = parse_vtt(
        "WEBVTT\n\n00:00:01.000 --> 00:00:03.000\n"
        "Select the edge and press\n\n00:00:03.000 --> 00:00:05.000\n"
        "the edge and press Control B to bevel\n",
        20,
    )
    assert len(cues) == 1
    assert cues[0].text == "Select the edge and press Control B to bevel"
    assert cues[0].start == 1 and cues[0].end == 5


@pytest.mark.parametrize(
    "url",
    [
        "http://www.youtube.com/api/timedtext",
        "https://localhost/api/timedtext",
        "https://127.0.0.1/api/timedtext",
        "https://www.youtube.com@localhost/api/timedtext",
        "https://www.youtube.com:8443/api/timedtext",
        "https://www.youtube.com/redirect",
    ],
)
def test_caption_endpoint_rejects_untrusted_locations(tutorial: Tutorial, url: str) -> None:
    data = {"subtitles": {tutorial.language: [{"ext": "vtt", "url": url}]}}
    with pytest.raises(ProcessingError, match="timed-text"):
        caption_url(data, tutorial.model_copy(update={"automatic": False}))


def test_caption_endpoint_uses_fixed_official_host(tutorial: Tutorial) -> None:
    url = "https://www.youtube.com/api/timedtext?v=abcdefghijk&lang=en"
    data = {"subtitles": {tutorial.language: [{"ext": "vtt", "url": url}]}}
    assert caption_url(data, tutorial.model_copy(update={"automatic": False})) == url


def test_ranking_uses_caption_provenance_chapters_version_and_duration() -> None:
    raw = {
        "id": "aqz-KE-bpKQ",
        "title": "Blender 4.3 glass material tutorial",
        "duration": 600,
        "language": "en",
        "channel": "Course",
        "subtitles": {"en": [{"ext": "vtt"}]},
        "chapters": [{"title": "Glass", "start_time": 0, "end_time": 600}],
    }
    manual = rank_metadata("Blender 4.3 glass", raw, "en")
    automatic = rank_metadata(
        "Blender 4.3 glass",
        {**raw, "subtitles": {}, "automatic_captions": {"en": [{"ext": "vtt"}]}},
        "en",
    )
    assert manual and automatic
    assert manual.score > automatic.score
    assert any("version" in reason for reason in manual.reasons)
    assert rank_metadata("Blender 4.3 glass", {**raw, "title": "Buy these shoes"}, "en") is None
    assert rank_metadata("Blender 4.3 glass", raw, "fr") is None
    assert rank_metadata("Blender 4.3 glass", {**raw, "is_live": True}, "en") is None
    assert rank_metadata("Blender 4.3 glass", {**raw, "duration": 9000}, "en") is None
    assert rank_metadata("Blender 4.3 glass", {**raw, "title": "Blender 4.2 glass"}, "en") is None


def test_caption_scoring_does_not_double_count_overlap() -> None:
    cues = [Cue(id=f"cue-{i}", start=0, end=10, text="Click the button") for i in range(1, 10)]
    score, reason = caption_score(cues, 100)
    assert "coverage 10%" in reason
    assert score < 22


def test_candidate_caption_failures_preserve_valid_results() -> None:
    contents = ["invalid header", "WEBVTT\n", CAPTIONS]
    evaluate = candidate_result(parse_vtt)
    with ThreadPoolExecutor(max_workers=3) as workers:
        results = list(workers.map(evaluate, contents, [60] * len(contents)))
    assert results[:2] == [None, None]
    assert results[2] == parse_vtt(CAPTIONS, 60)


def test_candidate_metadata_failures_preserve_valid_results(tutorial: Tutorial) -> None:
    evaluate = candidate_result(Tutorial.model_validate_json)
    with ThreadPoolExecutor(max_workers=3) as workers:
        results = list(workers.map(evaluate, ["invalid json", "{}", tutorial.model_dump_json()]))
    assert results == [None, None, tutorial]


def test_candidate_boundary_preserves_programming_errors() -> None:
    evaluate = candidate_result(caption_score)
    with pytest.raises(ZeroDivisionError):
        evaluate([], 0)


@pytest.mark.parametrize(
    "arguments",
    [
        ["search", "Blender", "--language", "!"],
        ["learn", "Blender", "--url", "https://example.com/video"],
        ["recall", "ab"],
        ["hud", "f" * 32, "--headless", "--no-frames"],
        ["save", "f" * 32, "--host", "codex"],
    ],
)
def test_fast_commands_report_expected_errors(store: FastStore, arguments: list[str]) -> None:
    result = CliRunner().invoke(app, [*arguments, "--cache", str(store.root)])
    assert result.exit_code == 2
    assert "ERROR:" in result.stderr
    assert "Traceback" not in result.output


@pytest.mark.parametrize("content", ["not json", '{"steps": []}'])
def test_submit_reports_invalid_results(
    store: FastStore, lesson: Lesson, tmp_path: Path, content: str
) -> None:
    draft = tmp_path / "draft.json"
    draft.write_text(content, encoding="utf-8")
    result = CliRunner().invoke(
        app,
        ["submit-operation", lesson.id, str(draft), "--cache", str(store.root)],
    )
    assert result.exit_code == 2
    assert "ERROR:" in result.stderr
    assert "Traceback" not in result.output


@pytest.mark.parametrize(
    "query,title,accepted",
    [
        ("Blender 4.3 glass roughness 0.1", "Blender 4.3 glass roughness tutorial", True),
        ("Blender 4.3 glass roughness 0.1", "Blender 4.2 glass roughness tutorial", False),
        ("Blender glass roughness 0.1", "Blender 4.3 glass roughness tutorial", True),
        ("Blender v4.3 glass", "Blender 4.2 glass tutorial", False),
        ("Blender glass version 4.3", "Blender 4.3 glass tutorial", True),
        ("Blender glass version 4.3", "Blender 4.2 glass tutorial", False),
        ("Blender 4.3 glass", "How to make glass in Blender 4.2", False),
        ("Blender 4.3 glass", "How to make glass in Blender 4.3", True),
        ("Unreal Engine 5.3 materials", "Create materials in Unreal Engine 5.2", False),
        ("Unreal Engine 5.3 materials", "Create materials in Unreal Engine 5.3", True),
        ("unreal engine 5.3 materials", "Create materials in Unreal Engine 5.2", False),
        ("How to make glass in Blender 4.3", "Blender 4.2 glass tutorial", False),
        ("Blender 4.3 roughness 0.1", "Blender 4.3 roughness 0.2 tutorial", True),
        ("Blender 4.3 glass", "Glass roughness 0.1 in Blender tutorial", True),
        ("Blender glass roughness 0.1", "Blender glass roughness 0.2 tutorial", True),
        ("Blender glass opacity 0.5", "Blender glass opacity 0.8 tutorial", True),
        ("Blender glass radius 1.5", "Blender glass radius 2.5 tutorial", True),
        ("Roughness 0.1 in Blender 4.3", "Roughness 0.2 in Blender 4.2", False),
        ("Roughness 0.1 in Blender 4.3", "Roughness 0.2 in Blender 4.3", True),
    ],
)
def test_version_filter_preserves_operation_parameters(
    query: str, title: str, accepted: bool
) -> None:
    raw = {
        "id": "aqz-KE-bpKQ",
        "title": title,
        "duration": 60,
        "subtitles": {"en": [{"ext": "vtt"}]},
    }
    assert (rank_metadata(query, raw, "en") is not None) == accepted


@pytest.mark.parametrize(
    "text", ["Select the password field", "Open the token count panel", "Change API key settings"]
)
def test_credential_ui_mentions_are_valid_evidence(text: str) -> None:
    assert normalize_query(text) == text
    cues = parse_vtt(f"WEBVTT\n\n00:00:00.000 --> 00:00:02.000\n{text}\n", 10)
    assert cues[0].text == text


@pytest.mark.parametrize(
    "text",
    [
        "password=hunter2",
        '"token": "example-secret"',
        "Authorization: Bearer example-secret",
        "Bearer example-secret",
        "Use sk-abcdefghijklmnopqrstuv",
        "Open https://user:secret@example.com",
        "Open https://example.com?token=secret",
    ],
)
def test_credential_values_remain_rejected(text: str) -> None:
    with pytest.raises(ValueError, match="credential"):
        clean_text(text)


def test_evidence_selection_keeps_related_context(tutorial: Tutorial) -> None:
    cues = [
        Cue(
            id=f"cue-{i + 1}",
            start=i * 5,
            end=i * 5 + 4,
            text="Select glass dispersion" if 80 <= i <= 85 else "Welcome to this tutorial",
        )
        for i in range(120)
    ]
    long_tutorial = tutorial.model_copy(update={"duration": 600})
    selected = select_evidence("glass dispersion", long_tutorial, cues)
    assert any(cue.start == 400 for cue in selected)
    assert any(cue.start == 395 for cue in selected)
    assert selected == sorted(selected, key=lambda cue: cue.start)
    assert len(selected) <= 160


def test_broad_question_keeps_early_middle_and_late_evidence(tutorial: Tutorial) -> None:
    cues = [
        Cue(id=f"cue-{i}", start=i * 10, end=i * 10 + 5, text="Select the Blender bevel tool")
        for i in range(60)
    ]
    selected = select_evidence(
        "Blender bevel tool", tutorial.model_copy(update={"duration": 600}), cues
    )
    assert any(cue.start < 60 for cue in selected)
    assert any(240 <= cue.start <= 360 for cue in selected)
    assert any(cue.start >= 540 for cue in selected)


def test_authored_steps_expose_shortcuts_checks_and_recovery(lesson: Lesson) -> None:
    step = lesson.draft.steps[1]
    assert step.shortcut and step.shortcut.text == "Ctrl+S"
    assert step.verify and step.recover
    assert step.menu is None
    assert lesson.draft.steps[0].menu is not None
    assert "watch?v=" in markdown(lesson)
    assert "Not established" in markdown(lesson)


@pytest.mark.parametrize(
    "change",
    [
        {"quote": "An unsupported quote"},
        {"cue_id": "cue-999"},
    ],
)
def test_every_claim_is_bound_to_an_actual_caption(
    store: FastStore, lesson: Lesson, change: dict[str, str]
) -> None:
    payload = lesson.draft.model_dump()
    payload["steps"][0]["action"].update(change)
    with pytest.raises(ValidationError, match="quote"):
        FastLearner(store).refine(lesson.id, Draft.model_validate(payload))


def test_shortcut_cannot_be_invented(store: FastStore, lesson: Lesson) -> None:
    payload = lesson.draft.model_dump()
    payload["steps"][1]["shortcut"]["text"] = "Cmd+S"
    with pytest.raises(ValidationError, match="verbatim"):
        FastLearner(store).refine(lesson.id, Draft.model_validate(payload))


def test_store_refine_recall_and_idempotence(store: FastStore, lesson: Lesson) -> None:
    learner = FastLearner(store)
    for language in ("auto", "en"):
        key = learner.request_key(lesson.query, language, None)
        store.write("requests", key, {"lesson_id": lesson.id})
    assert store.lesson(lesson.id) == lesson
    assert store.lookup("Blender 4.3 glass")[0] == lesson
    assert store.lookup("Premiere captions") == []
    refined = learner.refine(lesson.id, lesson.draft)
    assert refined.mode == "host"
    assert learner.refine(lesson.id, lesson.draft) == refined
    assert store.lookup("Blender 4.3 glass")[0] == refined
    learned, hit = learner.learn(lesson.query)
    assert hit and learned == refined
    learned, hit = learner.learn(lesson.query, language="en")
    assert hit and learned == refined


def test_corrupted_lesson_fails_at_read(store: FastStore, lesson: Lesson) -> None:
    changed = lesson.model_dump()
    changed["query"] = "Different operation"
    store.write("lessons", lesson.id, changed)
    with pytest.raises(ProcessingError, match="identifier"):
        store.lesson(lesson.id)


@pytest.mark.parametrize("mode", ["pending", "excerpts", "model"])
@pytest.mark.parametrize("language", ["en", "en-US", "auto"])
@pytest.mark.parametrize("explicit_url", [False, True])
def test_refine_preserves_actual_request_keys(
    store: FastStore,
    tutorial: Tutorial,
    mode: str,
    language: str,
    explicit_url: bool,
    authored_draft: Draft,
) -> None:
    tutorial = tutorial.model_copy(update={"language": "en-US"})
    cues = parse_vtt(CAPTIONS, tutorial.duration)
    learner = FastLearner(store)
    original = learner.compile(
        "Blender 4.3 glass",
        tutorial,
        cues,
        None if mode == "pending" else authored_draft,
        mode=mode,
    )
    url = tutorial.url if explicit_url else None
    key = learner.request_key(original.query, language, url)
    unrelated = store.key(["unrelated request"])
    store.write("requests", key, {"lesson_id": original.id})
    store.write("requests", unrelated, {"lesson_id": "f" * 32})
    refined = learner.refine(original.id, authored_draft)
    restored, hit = FastLearner(FastStore(store.root)).learn(
        original.query, language=language, url=url
    )
    assert hit and restored == refined
    revised = refined.draft.model_copy(update={"limitations": ["Confirm the active selection."]})
    latest = learner.refine(refined.id, revised)
    assert store.read("requests", key) == {"lesson_id": latest.id}
    assert store.read("requests", unrelated) == {"lesson_id": "f" * 32}
    assert len(list((store.root / "requests").glob("*.json"))) == 2


def test_evidence_character_budget(tutorial: Tutorial) -> None:
    cues = [
        Cue(id=f"cue-{i + 1}", start=float(i), end=float(i + 1), text="Select glass " * 80)
        for i in range(200)
    ]
    selected = select_evidence("glass", tutorial.model_copy(update={"duration": 200}), cues)
    assert 0 < sum(len(cue.text) for cue in selected) <= 24000


@pytest.mark.parametrize("field", ["action", "verify", "recover", "menu"])
def test_all_claim_categories_require_known_evidence(
    store: FastStore, lesson: Lesson, field: str
) -> None:
    payload = lesson.draft.model_dump()
    payload["steps"][0][field] = {"text": "Open File", "quote": "Open File", "cue_id": "cue-999"}
    with pytest.raises(ValidationError, match="quote"):
        FastLearner(store).refine(lesson.id, Draft.model_validate(payload))


def test_empty_draft_and_non_finite_times_rejected(tutorial: Tutorial) -> None:
    with pytest.raises(ValidationError):
        Draft(steps=[])
    with pytest.raises(ValidationError):
        Cue(id="cue-1", start=float("nan"), end=5, text="Select material")
    with pytest.raises(ValidationError):
        Cue(id="cue-1", start=0, end=1, text="   ")


def test_hud_escapes_source_markup(store: FastStore, tutorial: Tutorial) -> None:
    cue = Cue(id="cue-1", start=0, end=1, text="Open <strong>File</strong> & choose New")
    lesson = FastLearner(store).compile(
        "Open File menu",
        tutorial,
        [cue],
        Draft(steps=[Step(action=Claim(text=cue.text, cue_id=cue.id, quote=cue.text))]),
    )
    content = render_hud(store, lesson, frames=False).read_text()
    assert "&lt;strong&gt;File&lt;/strong&gt;" in content
    assert "Open <strong>File</strong>" not in content


def test_search_cache_persists_across_instances(store: FastStore, tutorial: Tutorial) -> None:
    key = store.key(["blender glass", "auto", 3])
    store.write("search", key, {"created_at": time.time(), "tutorials": [tutorial.model_dump()]})
    results, hit = TutorialSearch(FastStore(store.root)).search("  Blender  glass ")
    assert hit and results == [tutorial]
    assert not store.fresh({"created_at": time.time() - 8 * 86400}, 7 * 86400)


def test_learn_cache_runs_without_network_or_provider(store: FastStore, lesson: Lesson) -> None:
    key = FastLearner(store).request_key(lesson.query, "auto", None)
    store.write("requests", key, {"lesson_id": lesson.id})
    restored, hit = FastLearner(FastStore(store.root)).learn(lesson.query)
    assert hit and restored == lesson
    result = CliRunner().invoke(app, ["learn", lesson.query, "--cache", str(store.root), "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["cache_hit"] is True


def test_learning_from_persisted_captions_then_recalling(
    store: FastStore, tutorial: Tutorial, authored_draft: Draft
) -> None:
    query = "Blender 4.3 glass"
    store.write(
        "search",
        store.key([query.casefold(), "auto", 3]),
        {"created_at": time.time(), "tutorials": [tutorial.model_dump()]},
    )
    cues = parse_vtt(CAPTIONS, tutorial.duration)
    store.write(
        "media",
        store.key(["captions", tutorial.video_id, tutorial.language]),
        [cue.model_dump() for cue in cues],
    )
    learner = FastLearner(store)
    first, hit = learner.learn(query)
    assert not hit and first.draft is None and not first.ready
    second, hit = FastLearner(FastStore(store.root)).learn(query)
    assert hit and second == first
    assert learner.store.lookup(query) == []
    ready = learner.submit(first.id, OperationResult(lesson_id=first.id, draft=authored_draft))
    assert learner.store.lookup(query) == [ready]
    restored, hit = FastLearner(FastStore(store.root)).learn(query)
    assert hit and restored == ready


def test_install_validated_skill_and_preserve_edits(
    store: FastStore, lesson: Lesson, tmp_path: Path
) -> None:
    root = tmp_path / "skills"
    path, status = save_skill(store, lesson, root)
    assert status == "installed"
    assert validate_skill(path).valid
    assert frontmatter.load(path / "SKILL.md")["name"] == path.name
    assert save_skill(store, lesson, root) == (path, "unchanged")
    (path / "notes.md").write_text("User notes", encoding="utf-8")
    with pytest.raises(ProcessingError, match="different skill"):
        save_skill(store, lesson, root)
    assert (path / "notes.md").read_text() == "User notes"


@pytest.mark.parametrize("name", ["../lesson", "UpperCase", "a" * 65])
def test_invalid_skill_names_are_rejected(
    store: FastStore, lesson: Lesson, tmp_path: Path, name: str
) -> None:
    with pytest.raises(ProcessingError, match="Skill name"):
        save_skill(store, lesson, tmp_path / "skills", name)


def test_store_refuses_linked_files(store: FastStore, lesson: Lesson, tmp_path: Path) -> None:
    outside = tmp_path / "outside.json"
    outside.write_text(lesson.model_dump_json(), encoding="utf-8")
    key = "f" * 32
    store.path("lessons", key).symlink_to(outside)
    with pytest.raises(ProcessingError):
        store.lesson(key)
    with pytest.raises(ProcessingError):
        store.write("lessons", key, {})


@pytest.mark.parametrize(
    "value",
    [
        "https://localhost/watch?v=aqz-KE-bpKQ",
        "https://example.com/watch?v=aqz-KE-bpKQ",
        "http://youtube.com/watch?v=aqz-KE-bpKQ",
    ],
)
def test_remote_source_scope(value: str) -> None:
    with pytest.raises(ProcessingError):
        youtube_url(value)


def test_youtube_urls_are_canonical_and_queries_normalized() -> None:
    assert (
        youtube_url("https://youtu.be/aqz-KE-bpKQ?t=10")
        == "https://www.youtube.com/watch?v=aqz-KE-bpKQ"
    )
    assert normalize_query("  Blender   4.3 glass  ") == "Blender 4.3 glass"


def test_hud_is_local_escaped_and_headless_safe(store: FastStore, lesson: Lesson) -> None:
    path = render_hud(store, lesson, frames=False)
    content = path.read_text(encoding="utf-8")
    assert "<kbd>Ctrl</kbd>" in content and "<kbd>S</kbd>" in content
    assert 'aria-label="Ctrl+S"' in content
    assert "Content-Security-Policy" in content
    assert "<details" not in content and "<summary" not in content
    assert "Not established in the evidence" not in content
    assert '<span class="label">Menu</span>' in content
    assert 'aria-label="Keyboard shortcuts"' in content
    assert "<script" not in content
    assert not show_hud(path, headless=True)
    result = CliRunner().invoke(
        app, ["hud", lesson.id, "--cache", str(store.root), "--headless", "--no-frames"]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["opened"] is False


@pytest.mark.parametrize(
    "limitations",
    [
        [],
        ["The evidence does not establish how to confirm or cancel this operation."],
        [
            "Use the <Viewport> panel & confirm the active object.",
            "The tutorial demonstrates Blender 4.3.\nCheck the application version before acting.",
        ],
    ],
)
def test_hud_displays_all_authored_limitations(
    store: FastStore, lesson: Lesson, limitations: list[str]
) -> None:
    draft = lesson.require_draft().model_copy(update={"limitations": limitations})
    revised = FastLearner(store).compile(lesson.query, lesson.tutorial, lesson.cues, draft)
    content = render_hud(store, revised, frames=False).read_text(encoding="utf-8")
    heading = '<h2 id="evidence-limits-title">Evidence limits</h2>'
    if not limitations:
        assert heading not in content
        assert '<section class="evidence-limits"' not in content
        return
    assert content.index(heading) < content.index("<main>")
    assert "<details" not in content and "line-clamp" not in content
    for limitation in limitations:
        assert f"<li>{html.escape(limitation)}</li>" in content
    assert "<Viewport>" not in content


@pytest.mark.parametrize("source", ["control B", "ctrl shift B", "Command plus S", "Alt-Enter"])
def test_keycaps_preserve_source_and_platform(source: str) -> None:
    rendered = keycaps(source)
    assert f'aria-label="{source}"' in rendered
    assert "<kbd>" in rendered and "key-plus" in rendered
    if "command" not in source.casefold():
        assert "Command" not in rendered


def test_keycaps_escape_html() -> None:
    assert "<script>" not in keycaps("Ctrl+<script>")
    assert "&lt;script&gt;" in keycaps("Ctrl+<script>")


def test_keycaps_preserve_plus_and_minus_keys() -> None:
    assert "<kbd>+</kbd>" in keycaps("Ctrl++")
    assert "<kbd>-</kbd>" in keycaps("Ctrl+-")


@pytest.mark.parametrize(
    "source,chord_count,combination_count",
    [
        ("G then X", 2, 0),
        ("G THEN X", 2, 0),
        ("G, then X", 2, 0),
        ("Ctrl+K then Ctrl+C", 2, 2),
        ("Ctrl++ then Ctrl+-", 2, 2),
        ("G then X then Enter", 3, 0),
    ],
)
def test_keycaps_preserve_sequential_shortcuts(
    source: str, chord_count: int, combination_count: int
) -> None:
    rendered = keycaps(source)
    assert f'aria-label="{source}"' in rendered
    assert rendered.count('<span class="key-chord">') == chord_count
    assert rendered.count('<span class="key-sequence" aria-hidden="true">then</span>') == (
        chord_count - 1
    )
    assert rendered.count('<span class="key-plus" aria-hidden="true">+</span>') == combination_count
    assert "<kbd>then</kbd>" not in rendered and "<kbd>G,</kbd>" not in rendered
    if source == "Ctrl++ then Ctrl+-":
        assert "<kbd>+</kbd>" in rendered and "<kbd>-</kbd>" in rendered


def test_hud_preserves_shortcut_order_in_navigation_and_steps(
    store: FastStore, tutorial: Tutorial
) -> None:
    cue = Cue(id="cue-1", start=0, end=3, text="Press G then X to move along the X axis.")
    draft = Draft(
        steps=[
            Step(
                action=Claim(text=cue.text, cue_id=cue.id, quote=cue.text),
                shortcut=Claim(text="G then X", cue_id=cue.id, quote=cue.text),
            )
        ]
    )
    lesson = FastLearner(store).compile("Blender move along X", tutorial, [cue], draft)
    content = render_hud(store, lesson, frames=False).read_text(encoding="utf-8")
    assert content.count('<span class="key-sequence" aria-hidden="true">then</span>') == 2
    assert content.count("<kbd>G</kbd>") == content.count("<kbd>X</kbd>") == 2
    assert '<span class="key-plus"' not in content


def test_short_heading_does_not_remove_a_negation() -> None:
    text = "Do not press Control B before checking the selected geometry. " * 3
    assert action_heading(text, "Control B") == "Read before acting"


def test_hud_keeps_complete_long_evidence_in_readable_body(
    store: FastStore, tutorial: Tutorial
) -> None:
    text = "Select the edge in the viewport and press Control B to bevel it. " * 4
    cue = Cue(id="cue-1", start=0, end=10, text=text.strip())
    draft = Draft(steps=[Step(action=Claim(text=cue.text, cue_id=cue.id, quote=cue.text))])
    lesson = FastLearner(store).compile("Blender bevel tool", tutorial, [cue], draft)
    content = render_hud(store, lesson, frames=False).read_text()
    assert f'<p class="excerpt">{text.strip()}</p>' in content
    assert "<details" not in content and "line-clamp" not in content


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg is not installed")
def test_real_ffmpeg_frame_and_portable_export(
    store: FastStore, lesson: Lesson, tmp_path: Path
) -> None:
    media = tmp_path / "scene.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=320x180:d=5",
            "-c:v",
            "libx264",
            str(media),
        ],
        check=True,
        timeout=30,
    )
    frame = capture_frame(store, lesson, 1, media=media)
    with Image.open(frame) as image:
        assert image.size == (320, 180)
        assert image.getpixel((50, 50))[2] > 200
    assert capture_frame(store, lesson, 1, media=media) == frame
    assert capture_frames(store, lesson, [1, 1]) == {1: frame}
    pending = FastLearner(store).compile(
        lesson.query, lesson.tutorial, lesson.cues, None, mode="pending"
    )
    assert capture_frame(store, pending, cue_id="cue-1", media=media) == frame
    with pytest.raises(ProcessingError, match="outside the operation evidence"):
        capture_frame(store, pending, cue_id="cue-999", media=media)
    with pytest.raises(ProcessingError, match="not both"):
        capture_frame(store, pending, 1, cue_id="cue-1", media=media)
    evidence = json.loads((frame.parent / "evidence.json").read_text())
    assert evidence["timestamp"] == pytest.approx(0.6)
    assert evidence["source"] == "local"
    clip_frame = capture_frame(store, lesson, 2, media=media, clip_start=1)
    clip_evidence = json.loads((clip_frame.parent / "evidence.json").read_text())
    assert clip_evidence["source"] == "youtube"
    assert clip_evidence["timestamp"] == pytest.approx(1.5)
    path, _ = save_skill(store, lesson, tmp_path / "skills")
    assert (path / "assets" / "step-1.png").is_file()
    assert validate_skill(path).valid


def test_helper_installs_executable_runtime(store: FastStore, tmp_path: Path) -> None:
    root = tmp_path / "skills"
    path, status = install_helper_skill(store, root)
    assert status == "installed"
    assert "unfamiliar software" in frontmatter.load(path / "SKILL.md")["description"]
    assert (root / "video-to-skill" / "scripts" / "video-to-skill").is_file()
    assert install_helper_skill(store, root) == (path, "unchanged")

    assert uninstall_helper_skill(root) == (path, "removed")
    assert uninstall_helper_skill(root) == (path, "absent")
    path, _ = install_helper_skill(store, root)
    (path / "SKILL.md").write_text("edited by the user", encoding="utf-8")
    assert uninstall_helper_skill(root) == (path, "skipped")
    assert (path / "SKILL.md").is_file()


def test_real_mcp_stdio_search_recall_learn_save_and_errors(
    store: FastStore, lesson: Lesson, tmp_path: Path
) -> None:
    search_key = store.key([lesson.query.casefold(), "auto", 3])
    store.write(
        "search",
        search_key,
        {"created_at": time.time(), "tutorials": [lesson.tutorial.model_dump()]},
    )
    learner = FastLearner(store)
    pending = learner.compile(lesson.query, lesson.tutorial, lesson.cues, None, mode="pending")
    request_key = learner.request_key(lesson.query, "auto", None)
    store.write("requests", request_key, {"lesson_id": pending.id})

    async def exercise() -> None:
        parameters = StdioServerParameters(
            command=sys.executable,
            args=[
                "-m",
                "video_to_skill",
                "mcp",
                "--cache",
                str(store.root),
                "--skill-root",
                str(tmp_path / "skills"),
            ],
            env={**os.environ, "TMPDIR": str(tmp_path)},
        )
        async with (
            stdio_client(parameters) as (reader, writer),
            ClientSession(reader, writer) as client,
        ):
            initialized = await client.initialize()
            assert initialized.serverInfo.name == "video-to-skill"
            tools = await client.list_tools()
            assert {tool.name for tool in tools.tools} == {
                "search_tutorials",
                "learn_operation",
                "submit_operation",
                "recall_skills",
                "save_skill",
                "tutorial_frame",
            }
            learning_tool = next(tool for tool in tools.tools if tool.name == "learn_operation")
            assert learning_tool.annotations and not learning_tool.annotations.readOnlyHint
            for name in ("search_tutorials", "learn_operation", "recall_skills"):
                result = await client.call_tool(name, {"query": lesson.query})
                assert not result.isError
                assert result.structuredContent
                if name == "learn_operation":
                    assert result.structuredContent["status"] == "actions-required"
                    assert result.structuredContent["actions"][0]["kind"] == "dispatch-agent"
            blocked = await client.call_tool("save_skill", {"lesson_id": pending.id})
            assert blocked.isError
            assert not (tmp_path / "skills").exists()
            submission = OperationResult(lesson_id=pending.id, draft=lesson.require_draft())
            wrong = await client.call_tool(
                "submit_operation", {"lesson_id": lesson.id, "result": submission.model_dump()}
            )
            assert wrong.isError
            completed = await client.call_tool(
                "submit_operation", {"lesson_id": pending.id, "result": submission.model_dump()}
            )
            assert not completed.isError
            assert completed.structuredContent and completed.structuredContent["status"] == "ready"
            saved = await client.call_tool("save_skill", {"lesson_id": pending.id, "host": "codex"})
            assert not saved.isError
            assert saved.structuredContent and saved.structuredContent["status"] == "installed"
            invalid = await client.call_tool(
                "save_skill", {"lesson_id": lesson.id, "host": "unsupported"}
            )
            assert invalid.isError
            missing = await client.call_tool("recall_skills", {})
            assert missing.isError
            assert not (await client.call_tool("recall_skills", {"query": lesson.query})).isError
            await client.send_ping()

    asyncio.run(exercise())


@pytest.mark.parametrize("mode", ["pending", "excerpts", "model"])
def test_unfinished_operations_cannot_be_used_or_installed(
    store: FastStore, tutorial: Tutorial, authored_draft: Draft, tmp_path: Path, mode: str
) -> None:
    learner = FastLearner(store)
    pending = learner.compile(
        "Blender 4.3 glass",
        tutorial,
        parse_vtt(CAPTIONS, tutorial.duration),
        None if mode == "pending" else authored_draft,
        mode=mode,
    )
    assert not pending.ready
    assert store.lookup(pending.query) == []
    with pytest.raises(ProcessingError, match="subagent"):
        markdown(pending)
    with pytest.raises(ProcessingError, match="subagent"):
        render_hud(store, pending, frames=False)
    with pytest.raises(ProcessingError, match="subagent"):
        save_skill(store, pending, tmp_path / "skills")
    with pytest.raises(ProcessingError, match="subagent"):
        capture_frame(store, pending, 1)
    assert not (store.root / "hud").exists()
    assert not (tmp_path / "skills").exists()
    packet = learner.response(pending, cache_hit=True)
    assert packet["status"] == "actions-required"
    assert packet["actions"][0]["role"] == "operation-author"


def test_native_task_is_persistent_and_source_bound(
    store: FastStore, tutorial: Tutorial, authored_draft: Draft
) -> None:
    learner = FastLearner(store)
    pending = learner.compile(
        "Blender 4.3 glass", tutorial, parse_vtt(CAPTIONS, tutorial.duration), None, mode="pending"
    )
    response = learner.response(pending, cache_hit=False)
    task_path = Path(response["actions"][0]["task_path"])
    task = json.loads((task_path / "task.json").read_text())
    packet = json.loads((task_path / "packet.json").read_text())
    assert task["lesson_id"] == packet["lesson_id"] == pending.id
    assert packet["captions"] == [cue.model_dump() for cue in pending.cues]
    assert "lesson" not in response and "captions" not in response
    assert (task_path / "result-schema.json").is_file()
    assert task["submit"][0] == "submit-operation"
    result_path = Path(task["result_path"])
    assert result_path.parent.is_dir() and not result_path.exists()
    assert learner.response(pending, cache_hit=False) == response
    result = OperationResult(lesson_id=pending.id, draft=authored_draft)
    result_path.write_text(result.model_dump_json(), encoding="utf-8")
    submitted = CliRunner().invoke(app, [*task["submit"]])
    assert submitted.exit_code == 0, submitted.output
    completed = json.loads(submitted.stdout)
    assert completed["status"] == "ready" and completed["actions"] == []
    assert completed["lesson"]["mode"] == "host"
    assert store.current_lesson(pending.id).id == completed["lesson_id"]
    assert learner.response(pending, cache_hit=True)["status"] == "ready"
    assert result_path.read_text() == result.model_dump_json()


def test_task_artifact_drift_is_rejected(store: FastStore, tutorial: Tutorial) -> None:
    learner = FastLearner(store)
    pending = learner.compile(
        "Blender 4.3 glass", tutorial, parse_vtt(CAPTIONS, tutorial.duration), None, mode="pending"
    )
    response = learner.response(pending, cache_hit=False)
    task_path = Path(response["actions"][0]["task_path"])
    (task_path / "packet.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ProcessingError, match="artifact differs"):
        learner.response(pending, cache_hit=True)


def test_submission_rejects_wrong_task_and_conflicting_replay(
    store: FastStore, tutorial: Tutorial, authored_draft: Draft
) -> None:
    learner = FastLearner(store)
    pending = learner.compile(
        "Blender 4.3 glass", tutorial, parse_vtt(CAPTIONS, tutorial.duration), None, mode="pending"
    )
    wrong = OperationResult(lesson_id="f" * 32, draft=authored_draft)
    with pytest.raises(ProcessingError, match="different operation task"):
        learner.submit(pending.id, wrong)
    assert store.current_lesson(pending.id) == pending
    valid = OperationResult(lesson_id=pending.id, draft=authored_draft)
    ready = learner.submit(pending.id, valid)
    assert learner.submit(pending.id, valid) == ready
    changed = authored_draft.model_copy(
        update={"limitations": ["Different worker interpretation."]}
    )
    with pytest.raises(ProcessingError, match="different submitted result"):
        learner.submit(pending.id, OperationResult(lesson_id=pending.id, draft=changed))
    assert store.current_lesson(pending.id) == ready


def test_ready_receipt_recovers_interrupted_request_update(
    store: FastStore, tutorial: Tutorial, authored_draft: Draft
) -> None:
    learner = FastLearner(store)
    pending = learner.compile(
        "Blender 4.3 glass", tutorial, parse_vtt(CAPTIONS, tutorial.duration), None, mode="pending"
    )
    ready = learner.submit(pending.id, OperationResult(lesson_id=pending.id, draft=authored_draft))
    key = learner.request_key(pending.query, "auto", None)
    store.write("requests", key, {"lesson_id": pending.id})
    restored, hit = FastLearner(FastStore(store.root)).learn(pending.query)
    assert hit and restored == ready
    assert store.read("requests", key) == {"lesson_id": ready.id}


def test_submission_rejects_receipt_for_another_source(store: FastStore, lesson: Lesson) -> None:
    learner = FastLearner(store)
    pending = learner.compile(
        "Another Blender operation", lesson.tutorial, lesson.cues, None, mode="pending"
    )
    store.write("results", pending.id, {"lesson_id": lesson.id})
    with pytest.raises(ProcessingError, match="does not match its source evidence"):
        learner.submit(
            pending.id, OperationResult(lesson_id=pending.id, draft=lesson.require_draft())
        )


def test_revision_reuses_latest_result_and_rejects_cycles(store: FastStore, lesson: Lesson) -> None:
    learner = FastLearner(store)
    pending = learner.compile(lesson.query, lesson.tutorial, lesson.cues, None, mode="pending")
    original = OperationResult(lesson_id=pending.id, draft=lesson.require_draft())
    ready = learner.submit(pending.id, original)
    changed = ready.require_draft().model_copy(update={"limitations": ["Check the active scene."]})
    revised = learner.submit(ready.id, OperationResult(lesson_id=ready.id, draft=changed))
    assert store.current_lesson(pending.id) == revised
    assert store.lookup(lesson.query) == [revised]
    assert learner.submit(pending.id, original) == revised
    with pytest.raises(ProcessingError, match="reference cycle"):
        learner.submit(
            revised.id, OperationResult(lesson_id=revised.id, draft=ready.require_draft())
        )
    assert store.current_lesson(pending.id) == revised


def test_current_lesson_rejects_cyclic_receipts(store: FastStore, lesson: Lesson) -> None:
    store.write("results", lesson.id, {"lesson_id": lesson.id})
    with pytest.raises(ProcessingError, match="form a cycle"):
        store.current_lesson(lesson.id)


def test_learning_defers_hud_and_installation_until_worker_submission(
    store: FastStore, tutorial: Tutorial, authored_draft: Draft
) -> None:
    learner = FastLearner(store)
    pending = learner.compile(
        "Blender 4.3 glass", tutorial, parse_vtt(CAPTIONS, tutorial.duration), None, mode="pending"
    )
    store.write(
        "requests", learner.request_key(pending.query, "auto", None), {"lesson_id": pending.id}
    )
    result = CliRunner().invoke(
        app,
        [
            "learn",
            pending.query,
            "--cache",
            str(store.root),
            "--hud",
            "--headless",
            "--no-frames",
            "--save",
            "codex",
        ],
    )
    assert result.exit_code == 0, result.output
    response = json.loads(result.stdout)
    assert response["status"] == "actions-required"
    assert response["resume"]["hud"] and response["resume"]["save"] == "codex"
    assert response["resume"]["refresh"] is False
    assert "installation" not in response and "hud" not in response
    assert not (store.root / "packages").exists()
    assert not (store.root / "hud").exists()
    learner.submit(pending.id, OperationResult(lesson_id=pending.id, draft=authored_draft))
    resumed = CliRunner().invoke(
        app,
        [
            "learn",
            pending.query,
            "--cache",
            str(store.root),
            "--hud",
            "--headless",
            "--no-frames",
            "--json",
        ],
    )
    assert resumed.exit_code == 0, resumed.output
    assert json.loads(resumed.stdout)["status"] == "ready"
    assert Path(json.loads(resumed.stdout)["hud"]["path"]).is_file()


def test_operation_authoring_does_not_require_recognized_action_words(
    store: FastStore, tutorial: Tutorial
) -> None:
    query = "Blender material color"
    cues = [Cue(id="cue-1", start=0, end=1, text="The material color is blue.")]
    store.write(
        "search",
        store.key([query.casefold(), "auto", 3]),
        {"created_at": time.time(), "tutorials": [tutorial.model_dump()]},
    )
    store.write(
        "media",
        store.key(["captions", tutorial.video_id, tutorial.language]),
        [cue.model_dump() for cue in cues],
    )
    pending, hit = FastLearner(store).learn(query)
    assert not hit and pending.draft is None and pending.cues == cues


def test_standalone_provider_options_are_unavailable(store: FastStore) -> None:
    for option in ("--synthesize", "--model"):
        result = CliRunner().invoke(
            app, ["learn", "Blender bevel", option, "--cache", str(store.root)]
        )
        assert result.exit_code == 2
        assert "No such option" in result.output


def test_ranking_prefers_recent_videos_for_the_requested_system() -> None:
    from datetime import date, timedelta

    from video_to_skill.tutorial_search import preference

    def candidate(title: str, days: int) -> Tutorial:
        raw = {
            "id": "abcdefghijk",
            "title": title,
            "duration": 120,
            "upload_date": (date.today() - timedelta(days=days)).strftime("%Y%m%d"),
            "subtitles": {"en": [{"ext": "vtt"}]},
        }
        result = rank_metadata("OBS macOS noise filter", raw, "en")
        assert result is not None
        return result

    new_mac = candidate("OBS noise filter on macOS", 30)
    old_windows = candidate("OBS noise filter on Windows", 2000)
    query = "OBS macOS noise filter"
    assert preference(query, new_mac) == 30
    assert preference(query, old_windows) == -20
    assert any(reason.startswith("Warning: older") for reason in old_windows.reasons)
    assert any(reason.startswith("Warning: made for Windows") for reason in old_windows.reasons)


def _fake_search(monkeypatch: pytest.MonkeyPatch, captions: object) -> None:
    ids = [f"video{index}abcde" for index in range(6)]
    listing = {"entries": [{"id": video_id, "title": "Blender glass"} for video_id in ids]}
    monkeypatch.setattr(
        "video_to_skill.tutorial_search.ytdlp", lambda *args, **kwargs: json.dumps(listing)
    )
    monkeypatch.setattr(
        TutorialSearch,
        "_metadata",
        lambda self, url: {
            "id": url.rsplit("=", 1)[1],
            "title": "Blender glass",
            "duration": 120,
            "subtitles": {"en": [{"ext": "vtt"}]},
        },
    )
    monkeypatch.setattr(
        "video_to_skill.tutorial_search.caption_url", lambda *args: "https://example.invalid"
    )
    monkeypatch.setattr(TutorialSearch, "captions", captions)


def test_search_fetches_captions_only_for_the_best_candidates(
    store: FastStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetched: list[str] = []

    def captions(self: TutorialSearch, item: Tutorial, *, refresh: bool = False) -> object:
        fetched.append(item.video_id)
        return parse_vtt(CAPTIONS, 60)

    _fake_search(monkeypatch, captions)
    results, _ = TutorialSearch(store).search("Blender glass", limit=5)
    assert len(results) == len(fetched) == 3


def test_search_stops_at_the_first_rate_limit(
    store: FastStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetched: list[str] = []

    def captions(self: TutorialSearch, item: Tutorial, *, refresh: bool = False) -> object:
        fetched.append(item.video_id)
        raise RateLimitedError("HTTP 429")

    _fake_search(monkeypatch, captions)
    with pytest.raises(RateLimitedError):
        TutorialSearch(store).search("Blender glass")
    assert len(fetched) == 1


def test_import_browser_transcript_without_caption_download(
    store: FastStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        TutorialSearch,
        "_metadata",
        lambda self, url: {
            "id": "abcdefghijk",
            "title": "Blender glass",
            "duration": 30,
            "subtitles": {"en": [{"ext": "vtt", "url": "https://example.invalid"}]},
        },
    )
    monkeypatch.setattr(
        "video_to_skill.tutorial_search.caption_url", lambda *args: "https://example.invalid"
    )
    url = "https://www.youtube.com/watch?v=abcdefghijk"
    file = tmp_path / "transcript.txt"
    file.write_text("0:00\n0 Sekunden\nOpen the File menu\n0:12 select New\n", encoding="utf-8")
    result = CliRunner().invoke(
        app,
        [
            "import-captions",
            "Blender glass",
            *("--url", url),
            *("--file", str(file)),
            *("--cache", str(store.root)),
        ],
    )
    assert result.exit_code == 0, result.output
    search = TutorialSearch(store)
    cues = search.captions(search.inspect("Blender glass", url, "auto"))
    assert [(cue.start, cue.end) for cue in cues] == [(0, 12), (12, 30)]
    assert cues[0].text == "Open the File menu"
    with pytest.raises(ProcessingError):
        parse_transcript("no timestamps here", 30)
