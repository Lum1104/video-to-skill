from __future__ import annotations

import json
from collections.abc import Callable
from functools import wraps
from pathlib import Path
from typing import Annotated, ParamSpec, TypeVar

import httpx
import typer
from platformdirs import user_cache_path

from video_to_skill.authentication import browser_cookie_session
from video_to_skill.errors import ProcessingError, VideoToSkillError
from video_to_skill.fast_learn import FastLearner
from video_to_skill.fast_models import OperationResult
from video_to_skill.fast_output import capture_frame, markdown, render_hud, save_skill, show_hud
from video_to_skill.fast_store import FastStore
from video_to_skill.installation import SkillHost, host_skill_root
from video_to_skill.tutorial_search import TutorialSearch, fast_settings
from video_to_skill.utils import redact

DEFAULT_CACHE = user_cache_path("video-to-skill") / "fast"
CacheOption = Annotated[
    Path, typer.Option("--cache", help="Private fast-learning cache directory.")
]
P = ParamSpec("P")
T = TypeVar("T")


def command_errors(function: Callable[P, T]) -> Callable[P, T]:
    @wraps(function)
    def invoke(*args: P.args, **kwargs: P.kwargs) -> T:
        try:
            return function(*args, **kwargs)
        except (VideoToSkillError, ValueError, OSError, httpx.RequestError) as exc:
            message = (
                f"Network request failed ({type(exc).__name__})"
                if isinstance(exc, httpx.RequestError)
                else redact(str(exc))
            )
            typer.echo(f"ERROR: {message}", err=True)
            raise typer.Exit(2) from exc

    return invoke


def register_fast_commands(app: typer.Typer) -> None:
    @app.command("search")
    @command_errors
    def search(
        query: str,
        cache: CacheOption = DEFAULT_CACHE,
        language: str | None = None,
        limit: Annotated[int, typer.Option(min=1, max=5)] = 3,
        refresh: bool = False,
        source_platform: str = "youtube",
        asr_provider: str | None = None,
        config: Path | None = None,
    ) -> None:
        """Find relevant tutorials and inspect their actual captions before ranking them."""
        searcher = TutorialSearch(FastStore(cache), settings=fast_settings(config, asr_provider))
        results, hit = searcher.search(
            query, language=language, limit=limit, refresh=refresh, source_platform=source_platform
        )
        typer.echo(
            json.dumps(
                {
                    "cache_hit": hit,
                    "warnings": searcher.warnings,
                    "tutorials": [
                        {**item.model_dump(mode="json"), "url": item.url} for item in results
                    ],
                },
                ensure_ascii=False,
                indent=2,
            )
        )

    @app.command("import-captions")
    @command_errors
    def import_captions(
        query: str,
        url: Annotated[str, typer.Option(help="The video the transcript belongs to.")],
        file: Annotated[Path, typer.Option(help="WebVTT or timestamped transcript text.")],
        cache: CacheOption = DEFAULT_CACHE,
        language: str | None = None,
        config: Path | None = None,
    ) -> None:
        """Import authorized timed captions for the selected video or episode."""
        if file.stat().st_size > 2 * 1024 * 1024:
            raise ProcessingError("Caption file exceeds 2 MiB")
        tutorial, cues = TutorialSearch(
            FastStore(cache), settings=fast_settings(config)
        ).import_captions(query, url, file.read_text(encoding="utf-8-sig"), language=language)
        typer.echo(
            json.dumps({"video_id": tutorial.video_id, "url": tutorial.url, "cues": len(cues)})
        )

    @app.command("learn")
    @command_errors
    def learn(
        query: str,
        cache: CacheOption = DEFAULT_CACHE,
        language: str | None = None,
        url: str | None = None,
        refresh: bool = False,
        source_platform: str = "youtube",
        asr_provider: str | None = None,
        config: Path | None = None,
        hud: bool = False,
        headless: bool = False,
        frames: Annotated[bool, typer.Option("--frames/--no-frames")] = True,
        save: Annotated[
            SkillHost | None,
            typer.Option("--save", help="Save as a permanent Skill for this host."),
        ] = None,
        json_output: Annotated[bool, typer.Option("--json")] = False,
    ) -> None:
        """Prepare a native subagent task or reuse a validated operation."""
        store = FastStore(cache)
        settings = fast_settings(config, asr_provider).model_copy(update={"cache_root": store.root})
        probe = (
            [url]
            if url
            else (["https://www.bilibili.com/"] if source_platform == "bilibili" else [])
        )
        with browser_cookie_session(settings, probe) as authenticated:
            learner = FastLearner(store, settings=authenticated, config=config)
            language = learner.search.resolve_language(language)
            lesson, hit = learner.learn(
                query, language=language, url=url, refresh=refresh, source_platform=source_platform
            )
            output = learner.response(lesson, cache_hit=hit)
            if not lesson.ready:
                output["resume"] = {
                    "query": query,
                    "language": language,
                    "url": url,
                    "source_platform": lesson.tutorial.source_platform,
                    "asr_provider": asr_provider,
                    "config": str(config) if config else None,
                    "cache": str(store.root),
                    "hud": hud,
                    "headless": headless,
                    "frames": frames,
                    "save": save.value if save else None,
                    "refresh": False,
                }
                typer.echo(json.dumps(output, ensure_ascii=False, indent=2))
                return
            if hud:
                path = render_hud(store, lesson, frames=frames, settings=learner.settings)
                output["hud"] = {"path": str(path), "opened": show_hud(path, headless=headless)}
        if save:
            path, status = save_skill(store, lesson, host_skill_root(save))
            output["installation"] = {"path": str(path), "status": status}
        if json_output:
            typer.echo(json.dumps(output, ensure_ascii=False, indent=2))
        else:
            for warning in learner.search.warnings:
                typer.echo(f"WARNING: {warning}", err=True)
            typer.echo(markdown(lesson))
            typer.echo(f"Lesson: {lesson.id} | Cache hit: {hit}")
            for key in ("hud", "installation"):
                if key in output:
                    typer.echo(json.dumps(output[key], ensure_ascii=False))

    @app.command("recall")
    @command_errors
    def recall(query: str, cache: CacheOption = DEFAULT_CACHE) -> None:
        """Find previously learned operations entirely from local storage."""
        typer.echo(
            json.dumps(
                [item.model_dump(mode="json") for item in FastStore(cache).lookup(query)],
                ensure_ascii=False,
                indent=2,
            )
        )

    @app.command("save")
    @command_errors
    def save(
        lesson_id: str,
        host: Annotated[SkillHost, typer.Option("--host")],
        cache: CacheOption = DEFAULT_CACHE,
        name: str | None = None,
        project: bool = False,
    ) -> None:
        """Validate evidence and install a learned operation without replacing existing Skills."""
        store = FastStore(cache)
        lesson = store.current_lesson(lesson_id)
        path, status = save_skill(store, lesson, host_skill_root(host, project=project), name)
        typer.echo(json.dumps({"lesson_id": lesson.id, "path": str(path), "status": status}))

    @app.command("submit-operation")
    @command_errors
    def submit_operation(lesson_id: str, result: Path, cache: CacheOption = DEFAULT_CACHE) -> None:
        """Validate a native subagent result and mark the operation ready."""
        if result.stat().st_size > 128 * 1024:
            raise typer.BadParameter("Operation result exceeds 128 KiB")
        learner = FastLearner(FastStore(cache))
        lesson = learner.submit(lesson_id, OperationResult.model_validate_json(result.read_bytes()))
        typer.echo(
            json.dumps(learner.response(lesson, cache_hit=False), ensure_ascii=False, indent=2)
        )

    @app.command("tutorial-frame")
    @command_errors
    def tutorial_frame(
        lesson_id: str,
        cue_id: Annotated[str, typer.Option("--cue-id")],
        cache: CacheOption = DEFAULT_CACHE,
        config: Path | None = None,
    ) -> None:
        """Acquire a caption's video frame while the subagent authors the operation."""
        store = FastStore(cache)
        path = capture_frame(
            store, store.lesson(lesson_id), cue_id=cue_id, settings=fast_settings(config)
        )
        typer.echo(json.dumps({"path": str(path), "cue_id": cue_id}))

    @app.command("hud")
    @command_errors
    def hud(
        lesson_id: str,
        cache: CacheOption = DEFAULT_CACHE,
        headless: bool = False,
        frames: Annotated[bool, typer.Option("--frames/--no-frames")] = True,
        config: Path | None = None,
    ) -> None:
        """Show a cached operation card with large text, highlighted keys and video frames."""
        store = FastStore(cache)
        path = render_hud(
            store, store.current_lesson(lesson_id), frames=frames, settings=fast_settings(config)
        )
        typer.echo(json.dumps({"path": str(path), "opened": show_hud(path, headless=headless)}))

    @app.command("install-helper")
    @command_errors
    def install_helper(
        host: Annotated[SkillHost, typer.Option("--host")],
        project: bool = False,
        cache: CacheOption = DEFAULT_CACHE,
    ) -> None:
        """Install the automatic learning reminder and its executable runtime."""
        from video_to_skill.fast_helper import install_helper_skill

        path, status = install_helper_skill(
            FastStore(cache), host_skill_root(host, project=project)
        )
        typer.echo(json.dumps({"path": str(path), "status": status}))

    @app.command("mcp")
    @command_errors
    def mcp(
        cache: CacheOption = DEFAULT_CACHE,
        skill_root: Path | None = None,
        config: Path | None = None,
    ) -> None:
        """Serve tutorial search, learning, recall, frames and safe Skill installation over stdio."""
        from video_to_skill.fast_mcp import create_server

        create_server(
            FastStore(cache), skill_root=skill_root, settings=fast_settings(config), config=config
        ).run(transport="stdio")
