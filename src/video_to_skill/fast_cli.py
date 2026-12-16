from __future__ import annotations

import json
from collections.abc import Callable
from functools import wraps
from pathlib import Path
from typing import Annotated, ParamSpec, TypeVar

import httpx
import typer
from platformdirs import user_cache_path

from video_to_skill.errors import VideoToSkillError
from video_to_skill.fast_learn import FastLearner, evidence_packet
from video_to_skill.fast_models import Draft
from video_to_skill.fast_output import markdown, render_hud, save_skill, show_hud
from video_to_skill.fast_store import FastStore
from video_to_skill.installation import SkillHost, host_skill_root
from video_to_skill.tutorial_search import TutorialSearch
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
        language: str = "auto",
        limit: Annotated[int, typer.Option(min=1, max=5)] = 3,
        refresh: bool = False,
    ) -> None:
        """Find relevant tutorials and inspect their actual captions before ranking them."""
        results, hit = TutorialSearch(FastStore(cache)).search(
            query, language=language, limit=limit, refresh=refresh
        )
        typer.echo(
            json.dumps(
                {
                    "cache_hit": hit,
                    "tutorials": [
                        {**item.model_dump(mode="json"), "url": item.url} for item in results
                    ],
                },
                ensure_ascii=False,
                indent=2,
            )
        )

    @app.command("learn")
    @command_errors
    def learn(
        query: str,
        cache: CacheOption = DEFAULT_CACHE,
        language: str = "auto",
        url: str | None = None,
        refresh: bool = False,
        synthesize: bool = False,
        model: str = "gpt-4.1-mini",
        hud: bool = False,
        headless: bool = False,
        frames: Annotated[bool, typer.Option("--frames/--no-frames")] = True,
        save: Annotated[
            SkillHost | None,
            typer.Option("--save", help="Save as a permanent Skill for this host."),
        ] = None,
        json_output: Annotated[bool, typer.Option("--json")] = False,
    ) -> None:
        """Read a focused operation card, optionally show it on screen and save it."""
        store = FastStore(cache)
        lesson, hit = FastLearner(store).learn(
            query, language=language, url=url, refresh=refresh, use_model=synthesize, model=model
        )
        output = evidence_packet(lesson, cache_hit=hit)
        if hud:
            path = render_hud(store, lesson, frames=frames)
            output["hud"] = {"path": str(path), "opened": show_hud(path, headless=headless)}
        if save:
            path, status = save_skill(store, lesson, host_skill_root(save))
            output["installation"] = {"path": str(path), "status": status}
        if json_output:
            typer.echo(json.dumps(output, ensure_ascii=False, indent=2))
        else:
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
        draft: Path | None = None,
        project: bool = False,
    ) -> None:
        """Validate evidence and install a learned operation without replacing existing Skills."""
        store = FastStore(cache)
        lesson = store.lesson(lesson_id)
        if draft:
            if draft.stat().st_size > 128 * 1024:
                raise typer.BadParameter("Draft exceeds 128 KiB")
            lesson = FastLearner(store).refine(
                lesson_id, Draft.model_validate_json(draft.read_bytes())
            )
        path, status = save_skill(store, lesson, host_skill_root(host, project=project), name)
        typer.echo(json.dumps({"lesson_id": lesson.id, "path": str(path), "status": status}))

    @app.command("hud")
    @command_errors
    def hud(
        lesson_id: str,
        cache: CacheOption = DEFAULT_CACHE,
        headless: bool = False,
        frames: Annotated[bool, typer.Option("--frames/--no-frames")] = True,
    ) -> None:
        """Show a cached operation card with large text, highlighted keys and video frames."""
        store = FastStore(cache)
        path = render_hud(store, store.lesson(lesson_id), frames=frames)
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
    def mcp(cache: CacheOption = DEFAULT_CACHE, skill_root: Path | None = None) -> None:
        """Serve tutorial search, learning, recall, frames and safe Skill installation over stdio."""
        from video_to_skill.fast_mcp import create_server

        create_server(FastStore(cache), skill_root=skill_root).run(transport="stdio")
