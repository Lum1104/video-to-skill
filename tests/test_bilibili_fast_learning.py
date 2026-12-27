import asyncio
import json
import os
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from video_to_skill.bilibili_backend import BilibiliItem
from video_to_skill.cli import app
from video_to_skill.config import Settings
from video_to_skill.errors import DependencyError, ProcessingError
from video_to_skill.fast_learn import FastLearner
from video_to_skill.fast_mcp import create_server
from video_to_skill.fast_models import Cue, Tutorial, bilibili_url, tutorial_platform, tutorial_url
from video_to_skill.fast_store import FastStore
from video_to_skill.models import CaptionTrack, MaterializedSource, SourceDescriptor, SourcePlatform
from video_to_skill.sources import _source_from_bilibili
from video_to_skill.transcript import WhisperXTranscriber
from video_to_skill.tutorial_search import (
    TutorialSearch,
    bilibili_search_arguments,
    rank_bilibili_source,
    terms,
)
from video_to_skill.url_security import has_sensitive_url_parameters
from video_to_skill.utils import redact


def tutorial(*, avid: str = "170001", cid: int = 279786, page: int = 1) -> Tutorial:
    return Tutorial(
        video_id=avid if avid.startswith("BV") else f"av{avid}",
        source_platform="bilibili",
        avid=avid,
        cid=cid,
        page=page,
        title="Blender 玻璃材质操作教程",
        creator="字幕导入测试",
        duration=60,
        language="zh-CN",
        automatic=False,
    )


@pytest.mark.parametrize("name", ["SESSDATA", "bili_jct", "%53ESSDATA", "bili%5Fjct"])
def test_bilibili_session_parameters_are_never_canonicalized(name: str) -> None:
    url = f"https://www.bilibili.com/video/BV1vL411G7N7?{name}=test-credential-value"
    assert has_sensitive_url_parameters(url)
    with pytest.raises((ValueError, ProcessingError), match="credential"):
        bilibili_url(url)


@pytest.mark.parametrize("name", ["SESSDATA", "bili_jct"])
def test_bilibili_session_values_are_redacted(name: str) -> None:
    assert "test-credential-value" not in redact(f"{name}=test-credential-value")


@pytest.mark.parametrize(
    "value,expected",
    [
        ("BV17x411w7KC", "https://www.bilibili.com/video/BV17x411w7KC?p=1"),
        ("av170001", "https://www.bilibili.com/video/av170001?p=1"),
        ("http://www.bilibili.com/video/av170001", "https://www.bilibili.com/video/av170001?p=1"),
        (
            "https://m.bilibili.com/video/av170001?p=2",
            "https://www.bilibili.com/video/av170001?p=2",
        ),
        ("https://b23.tv/abc123", "https://b23.tv/abc123"),
        ("https://b23.tv/abc123?p=2", "https://b23.tv/abc123?p=2"),
    ],
)
def test_bilibili_urls_preserve_selected_episode(value: str, expected: str) -> None:
    assert bilibili_url(value) == expected
    assert tutorial_url(value) == expected
    assert tutorial_platform(value) == "bilibili"


@pytest.mark.parametrize(
    "value",
    [
        "https://www.bilibili.com.evil.example/video/av170001",
        "https://www.bilibili.com/video/av170001?p=0",
        "https://www.bilibili.com/video/av170001?p=1&p=2",
        "https://www.bilibili.com/video/av170001?p=-1",
        "https://www.bilibili.com/video/av170001?p=",
    ],
)
def test_bilibili_urls_reject_ambiguous_or_untrusted_targets(value: str) -> None:
    with pytest.raises(ProcessingError):
        bilibili_url(value)


def test_bilibili_urls_reject_credentials_before_canonicalization() -> None:
    with pytest.raises(ValueError, match="credential-bearing URL"):
        bilibili_url("https://user@www.bilibili.com/video/av170001")


def test_bilibili_identity_shares_aliases_and_separates_episodes() -> None:
    assert tutorial().cache_identity == tutorial(avid="BV17x411w7KC").cache_identity
    assert tutorial().cache_identity != tutorial(cid=279787, page=2).cache_identity
    assert tutorial(page=2).url.endswith("?p=2")


def test_youtube_serialization_preserves_existing_cache_identity() -> None:
    original = {
        "video_id": "aqz-KE-bpKQ",
        "title": "Blender operation",
        "creator": "Creator",
        "duration": 60.0,
        "language": "en",
        "automatic": False,
        "chapters": [],
        "score": 0.0,
        "reasons": [],
    }
    model = Tutorial.model_validate(original)
    assert model.model_dump() == original
    assert model.cache_identity == original["video_id"]


def test_chinese_ranking_uses_word_tokens_and_hydrated_metadata() -> None:
    assert {"玻璃", "材质"} <= terms("如何制作玻璃材质")
    source = SourceDescriptor(
        id="bilibili-cid279786",
        platform=SourcePlatform.BILIBILI,
        locator="https://www.bilibili.com/video/av170001?p=1",
        title="Blender 玻璃材质操作教程",
        creator="Creator",
        duration=60,
        metadata={"avid": "BV17x411w7KC", "cid": 279786, "page": 1},
    )
    result = rank_bilibili_source("Blender 如何制作玻璃材质", source, "auto")
    assert result is not None
    assert result.video_id == "BV17x411w7KC"
    assert result.language == "auto"
    assert result.caption_origin is None


def test_chinese_ranking_retains_course_title_and_episode_name() -> None:
    item = BilibiliItem(
        avid="170001",
        cid="279786",
        url="https://www.bilibili.com/video/av170001?p=2",
        title="Blender 倒角工具教程",
        name="第1节",
        cover_url="",
        planned_path="第1节",
        duration=60,
    )
    source = _source_from_bilibili(item, 2, 3)
    result = rank_bilibili_source("Blender 倒角工具", source, "zh")
    assert result is not None
    assert result.title == "Blender 倒角工具教程 — 第1节"
    assert result.page == 2
    assert result.reasons[0] == "Title matches 100% of query terms"


def test_bilibili_search_arguments_bound_requests_without_retries() -> None:
    arguments = bilibili_search_arguments("Blender 倒角工具")
    assert arguments[arguments.index("--socket-timeout") + 1] == "15"
    assert arguments[arguments.index("--retries") + 1] == "0"
    assert arguments[arguments.index("--extractor-retries") + 1] == "0"
    assert "--abort-on-error" in arguments
    assert "--flat-playlist" in arguments
    assert "--skip-download" in arguments
    assert arguments[-2:] == ["--", "bilisearch8:Blender 倒角工具"]
    assert not any("cookie" in argument for argument in arguments)


def test_imported_captions_are_shared_by_alias_not_episode(tmp_path: Path) -> None:
    store = FastStore(tmp_path / "fast")
    searcher = TutorialSearch(store)
    imported = searcher.cache_imported_captions(
        tutorial(), "0:00 打开材质面板。\n0:30 设置玻璃粗糙度。"
    )
    alias = tutorial(avid="BV17x411w7KC")
    assert TutorialSearch(store).captions(alias) == imported
    assert alias.caption_origin == "imported-caption"
    assert TutorialSearch(store).imported_captions(tutorial(cid=279787, page=2)) is None


def test_bilibili_import_replaces_all_request_mappings_and_retains_history(tmp_path: Path) -> None:
    store = FastStore(tmp_path / "fast")
    learner = FastLearner(store)
    original = learner.compile(
        "Blender 玻璃材质",
        tutorial(),
        [Cue(id="cue-1", start=0, end=60, text="打开材质面板。")],
        None,
        mode="pending",
    )
    request_keys = [
        learner.request_key(original.query, language, None, "bilibili")
        for language in ("auto", "zh-CN")
    ]
    for key in request_keys:
        store.write("requests", key, {"lesson_id": original.id})
    imported = tutorial().model_copy(update={"language": "auto"})
    learner.search.cache_imported_captions(imported, "0:00 打开材质面板。\n0:30 设置玻璃粗糙度。")
    replacement, hit = learner.learn(original.query, source_platform="bilibili")
    assert not hit
    assert replacement.id != original.id
    assert replacement.tutorial.caption_origin == "imported-caption"
    assert all(store.read("requests", key)["lesson_id"] == replacement.id for key in request_keys)
    assert store.lesson(original.id) == original
    assert learner.learn(original.query, source_platform="bilibili")[1]


def test_platform_search_caches_are_isolated(tmp_path: Path) -> None:
    store = FastStore(tmp_path / "fast")
    query = "Blender 玻璃材质"
    entry = tutorial()
    key = store.key(["bilibili", query.casefold(), "auto", 3])
    store.write("search", key, {"created_at": time.time(), "tutorials": [entry.model_dump()]})
    results, hit = TutorialSearch(store).search(query, source_platform="bilibili")
    assert hit and results == [entry]
    assert store.read("search", store.key([query.casefold(), "auto", 3])) is None


def test_cli_exposes_platform_and_explicit_asr_configuration() -> None:
    for command in ("search", "learn"):
        result = CliRunner().invoke(app, [command, "--help"], env={"NO_COLOR": "1", "TERM": "dumb"})
        assert result.exit_code == 0
        assert "--source-platform" in result.stdout
        assert "--asr-provider" in result.stdout
        assert "--config" in result.stdout


def test_mcp_exposes_platform_and_explicit_asr_configuration(tmp_path: Path) -> None:
    server = create_server(FastStore(tmp_path / "fast"))
    tools = asyncio.run(server.list_tools())
    for tool in tools:
        properties = tool.inputSchema["properties"]
        assert "config" not in properties
        if tool.name in {"search_tutorials", "learn_operation"}:
            assert properties["source_platform"]["enum"] == ["youtube", "bilibili"]
            assert "asr_provider" in properties


def test_cached_media_validation_enforces_scope_and_current_limit(tmp_path: Path) -> None:
    store = FastStore(tmp_path / "fast")
    path = store.root / "clip.mp4"
    store.workspace.write_file_bytes(path, b"media-validation-input")
    store.validate_artifact(path, max_bytes=100)
    with pytest.raises(ProcessingError, match="size limit"):
        store.validate_artifact(path, max_bytes=1)
    with pytest.raises(ProcessingError):
        store.validate_artifact(tmp_path / "outside.mp4", max_bytes=100)
    linked = store.root / "linked.mp4"
    os.symlink(path, linked)
    with pytest.raises(ProcessingError, match="unsafe or symlinked"):
        store.validate_artifact(linked, max_bytes=100)


def test_author_task_preserves_explicit_frame_config_without_credentials(tmp_path: Path) -> None:
    store = FastStore(tmp_path / "fast")
    config = store.root / "bilibili.toml"
    store.workspace.write_file_bytes(config, b'asr_provider = "none"\n')
    learner = FastLearner(store, config=config)
    pending = learner.compile(
        "Blender 玻璃材质",
        tutorial(),
        [Cue(id="cue-1", start=0, end=30, text="打开材质面板。")],
        None,
        mode="pending",
    )
    response = learner.response(pending, cache_hit=False)
    task_path = Path(response["actions"][0]["task_path"]) / "task.json"
    task = json.loads(store.workspace.read_file_bytes(task_path))
    assert task["frame"][-2:] == ["--config", str(config)]
    assert "--config" not in task["submit"]
    assert FastLearner(store).response(pending, cache_hit=True)["status"] == "actions-required"


def retained_caption(store: FastStore, selected: Tutorial, content: str) -> None:
    directory = store.path("media", store.key(["assets", selected.cache_identity]), "")
    path = directory / "captions.zh-CN.vtt"
    store.workspace.write_file_bytes(path, content.encode("utf-8"))
    source = SourceDescriptor(
        id=f"bilibili-cid{selected.cid}",
        platform=SourcePlatform.BILIBILI,
        locator=selected.url,
        title=selected.title,
        duration=selected.duration,
        captions=[CaptionTrack(language="zh-CN", extension="vtt", filename=path.name)],
        metadata={"avid": selected.avid, "cid": selected.cid, "page": selected.page},
    )
    materialized = MaterializedSource(
        source=source,
        directory=directory,
        caption_paths=[path],
        content_hash="retained-caption",
    )
    store.write(
        "media", store.key(["source", selected.cache_identity]), source.model_dump(mode="json")
    )
    store.write(
        "media",
        store.key(["materialized", selected.cache_identity, "captions", selected.language]),
        materialized.model_dump(mode="json"),
    )


def test_invalid_asr_provider_fails_before_audio_materialization(tmp_path: Path) -> None:
    store = FastStore(tmp_path / "fast")
    selected = tutorial()
    retained_caption(store, selected, "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\n打开面板。\n")
    searcher = TutorialSearch(store, Settings(asr_provider="missing-asr-provider"))
    with pytest.raises(DependencyError, match="Unknown ASR provider 'missing-asr-provider'"):
        searcher.captions(selected)
    assert (
        store.read("media", store.key(["materialized", selected.cache_identity, "audio"])) is None
    )


@pytest.mark.skipif(WhisperXTranscriber().available(), reason="WhisperX is installed")
def test_unavailable_asr_dependency_fails_before_audio_materialization(tmp_path: Path) -> None:
    store = FastStore(tmp_path / "fast")
    selected = tutorial()
    retained_caption(store, selected, "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\n打开面板。\n")
    with pytest.raises(DependencyError, match="ASR provider 'whisperx' is unavailable"):
        TutorialSearch(store, Settings(asr_provider="whisperx")).captions(selected)
    assert (
        store.read("media", store.key(["materialized", selected.cache_identity, "audio"])) is None
    )


def test_implicit_asr_does_not_materialize_audio(tmp_path: Path) -> None:
    store = FastStore(tmp_path / "fast")
    selected = tutorial()
    retained_caption(store, selected, "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\n打开面板。\n")
    with pytest.raises(ProcessingError, match="Configure asr_provider explicitly"):
        TutorialSearch(store, Settings()).captions(selected)
    assert (
        store.read("media", store.key(["materialized", selected.cache_identity, "audio"])) is None
    )


def test_unsupported_asr_language_fails_before_audio_materialization(tmp_path: Path) -> None:
    pytest.importorskip("faster_whisper.tokenizer")
    store = FastStore(tmp_path / "fast")
    selected = tutorial().model_copy(update={"language": "zxx"})
    retained_caption(store, selected, "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\n打开面板。\n")
    with pytest.raises(ProcessingError, match="Whisper does not support"):
        TutorialSearch(store, Settings(asr_provider="faster-whisper")).captions(selected)
    assert (
        store.read("media", store.key(["materialized", selected.cache_identity, "audio"])) is None
    )


def test_adequate_captions_do_not_require_configured_asr_provider(tmp_path: Path) -> None:
    store = FastStore(tmp_path / "fast")
    selected = tutorial()
    retained_caption(store, selected, "WEBVTT\n\n00:00:00.000 --> 00:01:00.000\n打开材质面板。\n")
    cues = TutorialSearch(store, Settings(asr_provider="missing-asr-provider")).captions(selected)
    assert cues == [Cue(id="cue-1", start=0, end=60, text="打开材质面板。")]
    assert selected.caption_origin == "manual-caption"


def test_same_caption_text_preserves_imported_origin_after_cache_replacement(
    tmp_path: Path,
) -> None:
    store = FastStore(tmp_path / "fast")
    learner = FastLearner(store, Settings(asr_provider="missing-asr-provider"))
    selected = tutorial().model_copy(update={"caption_origin": "auto-caption", "automatic": True})
    cues = [Cue(id="cue-1", start=0, end=60, text="打开材质面板。")]
    original = learner.compile("Blender 玻璃材质", selected, cues, None, mode="pending")
    key = learner.request_key(original.query, "auto", None, "bilibili")
    store.write("requests", key, {"lesson_id": original.id})
    learner.search.cache_imported_captions(selected.model_copy(), "0:00 打开材质面板。")
    replacement, hit = learner.learn(original.query, source_platform="bilibili")
    assert not hit and replacement.id != original.id
    assert replacement.cues == original.cues
    assert replacement.tutorial.caption_origin == "imported-caption"
    assert not replacement.tutorial.automatic
    cached, hit = learner.learn(original.query, source_platform="bilibili")
    assert hit and cached == replacement
    assert learner.search.captions(cached.tutorial) == cues
    assert store.lesson(original.id).tutorial.caption_origin == "auto-caption"


def test_terms_preserves_non_latin_scripts_and_single_char_cjk() -> None:
    assert terms("настройка материала") == {"настройка", "материала"}
    assert terms("Überblenden réglage") == {"überblenden", "réglage"}
    assert {"ブレンダー", "ガラス"} <= terms("ブレンダー ガラス")
    assert {"블렌더", "유리"} <= terms("블렌더 유리")
    assert terms("怎么画") == {"画"}


def test_chinese_tokenizer_uses_cache_outside_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from video_to_skill.tutorial_search import chinese_tokenizer

    monkeypatch.chdir(tmp_path)
    chinese_tokenizer.cache_clear()
    try:
        tokenizer = chinese_tokenizer()
        assert not Path(tokenizer.tmp_dir).is_relative_to(tmp_path)
        assert not (tmp_path / ".video-to-skill").exists()
    finally:
        chinese_tokenizer.cache_clear()


def test_bilibili_search_skips_invalid_entries_and_uncaptioned_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from video_to_skill import tutorial_search as search_module
    from video_to_skill.errors import SourceError

    store = FastStore(tmp_path / "fast")
    first = SourceDescriptor(
        id="bilibili-cid101",
        platform=SourcePlatform.BILIBILI,
        locator="https://www.bilibili.com/video/BV1vL411G7N7?p=1",
        title="Blender 玻璃材质操作教程",
        creator="A",
        duration=120,
        metadata={"avid": "BV1vL411G7N7", "cid": 101, "page": 1},
    )
    second = SourceDescriptor(
        id="bilibili-cid202",
        platform=SourcePlatform.BILIBILI,
        locator="https://www.bilibili.com/video/BV1qW411b7tz?p=1",
        title="Blender 玻璃材质设置",
        creator="B",
        duration=120,
        metadata={"avid": "BV1qW411b7tz", "cid": 202, "page": 1},
    )
    monkeypatch.setattr(
        search_module,
        "bilibili_search_metadata",
        lambda _query: {
            "entries": [
                {"url": "https://www.bilibili.com/bangumi/play/ep1", "title": "番剧"},
                {"url": first.locator, "title": first.title},
                {"url": second.locator, "title": second.title},
            ]
        },
    )
    monkeypatch.setattr(
        search_module.BilibiliSourceAdapter,
        "inspect",
        lambda _self, url, _settings, batch=False: [first if "BV1vL411G7N7" in url else second],
    )

    searcher = TutorialSearch(store)

    def fake_captions(candidate: Tutorial, *, refresh: bool = False) -> list[Cue]:
        del refresh
        if candidate.cid == 101:
            raise SourceError(
                "Bilibili returned no adequate speech subtitles for this authorized account."
            )
        candidate.caption_origin = "manual-caption"
        return [
            Cue(id="cue-1", start=0, end=60, text="点击新建材质并选择玻璃着色器调整粗糙度设置。"),
            Cue(id="cue-2", start=60, end=120, text="打开渲染预览并切换光照检查透明反射效果。"),
        ]

    monkeypatch.setattr(searcher, "captions", fake_captions)
    results, hit = searcher.search("Blender 玻璃材质", source_platform="bilibili", language="zh")
    assert not hit
    assert [item.cid for item in results] == [202]


def test_cached_learn_skips_cookie_session(tmp_path: Path) -> None:
    store = FastStore(tmp_path / "fast")
    query = "Blender 玻璃材质"
    learner = FastLearner(store)
    cached = learner.compile(
        query,
        tutorial(),
        [Cue(id="cue-1", start=0, end=60, text="打开材质面板。")],
        None,
        mode="pending",
    )
    store.write(
        "requests",
        learner.request_key(query, "auto", None, "bilibili"),
        {"lesson_id": cached.id},
    )
    config = tmp_path / "missing-cookie.toml"
    config.write_text(
        f'[video_to_skill]\ncookies_file = "{(tmp_path / "absent.txt").as_posix()}"\n',
        encoding="utf-8",
    )
    result = CliRunner().invoke(
        app,
        [
            "learn",
            query,
            "--cache",
            str(store.root),
            "--config",
            str(config),
            "--source-platform",
            "bilibili",
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["cache_hit"] is True
    assert payload["lesson_id"] == cached.id


def test_bilibili_refresh_with_regional_language_preserves_imported_captions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = FastStore(tmp_path / "fast")
    searcher = TutorialSearch(store)
    imported_tutorial = tutorial().model_copy(update={"language": "zh"})
    imported = searcher.cache_imported_captions(
        imported_tutorial, "0:00 打开材质面板。\n0:30 调整玻璃粗糙度。"
    )

    def unexpected_materialize(*_args: object, **_kwargs: object) -> MaterializedSource:
        raise AssertionError("Refresh must not overwrite or re-fetch matching imported captions")

    monkeypatch.setattr(searcher, "materialize", unexpected_materialize)
    requested = tutorial().model_copy(update={"language": "zh-CN"})
    cues = searcher.captions(requested, refresh=True)
    assert cues == imported
    assert requested.language == "zh"
    assert requested.caption_origin == "imported-caption"
    assert not requested.automatic


def test_youtube_learn_with_url_does_not_open_cookie_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = FastStore(tmp_path / "fast")
    settings = Settings(cookies_file=tmp_path / "absent.txt", cache_root=store.root)
    learner = FastLearner(store, settings=settings)
    yt = Tutorial(
        video_id="aqz-KE-bpKQ",
        title="Blender glass material",
        creator="Creator",
        duration=60,
        language="en",
        automatic=False,
    )
    cues = [Cue(id="cue-1", start=0, end=30, text="Click Material Properties and set IOR.")]
    monkeypatch.setattr(learner.search, "inspect", lambda *_args, **_kwargs: yt)
    monkeypatch.setattr(learner.search, "captions", lambda *_args, **_kwargs: cues)
    lesson, hit = learner.learn(
        "Blender glass material", url="https://www.youtube.com/watch?v=aqz-KE-bpKQ"
    )
    assert not hit
    assert lesson.tutorial.video_id == "aqz-KE-bpKQ"
