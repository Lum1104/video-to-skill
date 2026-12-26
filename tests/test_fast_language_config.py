import asyncio
import inspect
import json
import time
from pathlib import Path

import pytest
from typer.main import get_command
from typer.testing import CliRunner

from video_to_skill.cli import app
from video_to_skill.config import Settings
from video_to_skill.fast_learn import FastLearner
from video_to_skill.fast_mcp import create_server
from video_to_skill.fast_models import Cue, Lesson, Tutorial
from video_to_skill.fast_store import FastStore
from video_to_skill.tutorial_search import TutorialSearch, fast_settings


@pytest.fixture
def language_cache(tmp_path: Path) -> tuple[FastStore, Path, str, dict[str, Lesson]]:
    store = FastStore(tmp_path / "fast")
    config = tmp_path / "settings.toml"
    config.write_text(
        '[video_to_skill]\nlanguage = "zh"\nasr_provider = "none"\n', encoding="utf-8"
    )
    query = "Blender 材质设置"
    learner = FastLearner(store, settings=fast_settings(config))
    lessons = {}
    for language in ("zh", "auto"):
        tutorial = Tutorial(
            video_id="av170001",
            source_platform="bilibili",
            avid="170001",
            cid=279786,
            page=1,
            title="Blender 材质设置",
            creator="字幕导入测试",
            duration=60,
            language=language,
            automatic=False,
            caption_origin="imported-caption",
        )
        lesson = learner.compile(
            query,
            tutorial,
            [Cue(id="cue-1", start=0, end=30, text="打开材质设置。")],
            None,
            mode="pending",
        )
        lessons[language] = lesson
        store.write(
            "requests",
            learner.request_key(query, language, None, "bilibili"),
            {"lesson_id": lesson.id},
        )
        store.write(
            "search",
            store.key(["bilibili", query.casefold(), language, 3]),
            {"created_at": time.time(), "tutorials": [tutorial.model_dump(mode="json")]},
        )
    return store, config, query, lessons


def test_configured_language_is_resolved_before_search_and_request_cache(
    language_cache: tuple[FastStore, Path, str, dict[str, Lesson]],
) -> None:
    store, config, query, lessons = language_cache
    settings = fast_settings(config)
    assert settings.language == "zh"
    searcher = TutorialSearch(store, settings=settings)
    learner = FastLearner(store, settings=settings)
    assert learner.request_key(query, None, None, "bilibili") == learner.request_key(
        query, "zh", None, "bilibili"
    )
    assert learner.request_key(query, None, None, "bilibili") != learner.request_key(
        query, "auto", None, "bilibili"
    )
    for requested, expected in ((None, "zh"), ("auto", "auto")):
        tutorials, search_hit = searcher.search(
            query, language=requested, source_platform="bilibili"
        )
        lesson, lesson_hit = learner.learn(query, language=requested, source_platform="bilibili")
        assert search_hit and lesson_hit
        assert tutorials[0].language == expected
        assert lesson.id == lessons[expected].id


@pytest.mark.parametrize("command", ["search", "learn"])
@pytest.mark.parametrize("language", [None, "auto"])
def test_cli_passes_configured_or_explicit_language(
    language_cache: tuple[FastStore, Path, str, dict[str, Lesson]],
    command: str,
    language: str | None,
) -> None:
    store, config, query, lessons = language_cache
    arguments = [
        command,
        query,
        "--cache",
        str(store.root),
        "--config",
        str(config),
        "--source-platform",
        "bilibili",
    ]
    if language is not None:
        arguments.extend(["--language", language])
    if command == "learn":
        arguments.append("--json")
    result = CliRunner().invoke(app, arguments)
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    expected = "zh" if language is None else language
    assert payload["cache_hit"]
    if command == "search":
        assert payload["tutorials"][0]["language"] == expected
    else:
        assert payload["lesson_id"] == lessons[expected].id
        assert payload["resume"]["language"] == expected


@pytest.mark.parametrize("tool_name", ["search_tutorials", "learn_operation"])
@pytest.mark.parametrize("language", [None, "auto"])
@pytest.mark.parametrize("config_location", ["server", "tool"])
def test_mcp_passes_configured_or_explicit_language(
    language_cache: tuple[FastStore, Path, str, dict[str, Lesson]],
    tool_name: str,
    language: str | None,
    config_location: str,
) -> None:
    store, config, query, lessons = language_cache
    server = create_server(store, config=config if config_location == "server" else None)
    arguments = {"query": query, "source_platform": "bilibili"}
    if language is not None:
        arguments["language"] = language
    if config_location == "tool":
        arguments["config"] = str(config)
    payload = asyncio.run(server._tool_manager.call_tool(tool_name, arguments))
    expected = "zh" if language is None else language
    assert payload["cache_hit"]
    if tool_name == "search_tutorials":
        assert payload["tutorials"][0]["language"] == expected
    else:
        assert payload["lesson_id"] == lessons[expected].id


def test_import_and_inspection_share_unset_language_semantics(
    language_cache: tuple[FastStore, Path, str, dict[str, Lesson]],
) -> None:
    store, config, _query, _lessons = language_cache
    command = get_command(app).commands["import-captions"]
    language_option = next(
        parameter for parameter in command.params if parameter.name == "language"
    )
    assert language_option.default is None
    for function in (TutorialSearch.import_captions, TutorialSearch.inspect):
        assert inspect.signature(function).parameters["language"].default is None
    searcher = TutorialSearch(store, settings=fast_settings(config))
    assert searcher.resolve_language() == "zh"
    assert searcher.resolve_language("auto") == "auto"


def test_unconfigured_youtube_keeps_auto_language_and_existing_request_key(tmp_path: Path) -> None:
    store = FastStore(tmp_path / "fast")
    learner = FastLearner(store, Settings())
    query = "Blender material settings"
    tutorial = Tutorial(
        video_id="aqz-KE-bpKQ",
        title="Blender material settings",
        creator="Caption import test",
        duration=60,
        language="auto",
        automatic=False,
    )
    lesson = learner.compile(
        query,
        tutorial,
        [Cue(id="cue-1", start=0, end=30, text="Open the material settings.")],
        None,
        mode="pending",
    )
    expected_key = store.key([query.casefold(), "auto", None, "host-worker-v1"])
    assert learner.request_key(query, None, None) == expected_key
    store.write("requests", expected_key, {"lesson_id": lesson.id})
    store.write(
        "search",
        store.key([query.casefold(), "auto", 3]),
        {"created_at": time.time(), "tutorials": [tutorial.model_dump(mode="json")]},
    )
    assert learner.learn(query) == (lesson, True)
    tutorials, hit = learner.search.search(query)
    assert hit and tutorials == [tutorial]
