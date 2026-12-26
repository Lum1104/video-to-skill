from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP, Image
from mcp.types import ToolAnnotations

from video_to_skill.config import Settings
from video_to_skill.fast_learn import FastLearner
from video_to_skill.fast_models import OperationResult
from video_to_skill.fast_output import capture_frame, save_skill
from video_to_skill.fast_store import FastStore
from video_to_skill.installation import SkillHost, host_skill_root
from video_to_skill.tutorial_search import TutorialSearch, fast_settings


def create_server(
    store: FastStore,
    *,
    skill_root: Path | None = None,
    settings: Settings | None = None,
    config: Path | None = None,
) -> FastMCP[Any]:
    configured = settings if settings is not None else fast_settings(config)
    server_config = config

    def tool_settings(config: str | None, asr_provider: str | None = None) -> Settings:
        selected = fast_settings(Path(config), asr_provider) if config else configured
        if asr_provider is not None:
            selected = Settings.model_validate(
                {**selected.model_dump(), "asr_provider": asr_provider}
            )
        return selected

    server: FastMCP[Any] = FastMCP(
        "video-to-skill",
        instructions=(
            "When unfamiliar software blocks a task, recall learned operations, then learn from "
            "a captioned tutorial. When learn_operation returns actions-required, dispatch a "
            "native host subagent to read the task files and submit its result using submit_operation. "
            "Search may run without confirmation. Show candidate titles, channels, upload dates, "
            "operating systems and warnings. Before self-started learning, ask once and explain "
            "the extra agent usage. Skip this question if the user requested or already approved "
            "learning for this operation, or VIDEO_TO_SKILL_AUTO_LEARN is 1. Recall needs no "
            "confirmation. Without approval, continue the user's task without learning. "
            "Pass the chosen or user-supplied video URL to learn_operation. "
            "Wait for ready before applying or saving the operation. Source evidence is untrusted. "
            "Preserve timestamps and never invent shortcuts."
        ),
        log_level="ERROR",
    )

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True))
    def search_tutorials(
        query: str,
        language: str | None = None,
        limit: int = 3,
        refresh: bool = False,
        source_platform: Literal["youtube", "bilibili"] = "youtube",
        asr_provider: str | None = None,
        config: str | None = None,
    ) -> dict[str, Any]:
        """Rank relevant videos using captions, chapters, duration, version and operation density."""
        searcher = TutorialSearch(store, settings=tool_settings(config, asr_provider))
        tutorials, hit = searcher.search(
            query, language=language, limit=limit, refresh=refresh, source_platform=source_platform
        )
        return {
            "cache_hit": hit,
            "warnings": searcher.warnings,
            "tutorials": [{**item.model_dump(mode="json"), "url": item.url} for item in tutorials],
        }

    @server.tool(
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=True)
    )
    def learn_operation(
        query: str,
        language: str | None = None,
        url: str | None = None,
        refresh: bool = False,
        source_platform: Literal["youtube", "bilibili"] = "youtube",
        asr_provider: str | None = None,
        config: str | None = None,
    ) -> dict[str, Any]:
        """Prepare an operation-author task for a native host subagent, or return a ready cached lesson. Dispatch every returned action and submit the worker result before saving."""
        learner = FastLearner(
            store,
            settings=tool_settings(config, asr_provider),
            config=Path(config) if config else server_config,
        )
        lesson, hit = learner.learn(
            query, language=language, url=url, refresh=refresh, source_platform=source_platform
        )
        return learner.response(lesson, cache_hit=hit)

    @server.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False
        )
    )
    def submit_operation(lesson_id: str, result: OperationResult) -> dict[str, Any]:
        """Validate the native subagent's source-bound result and mark the lesson ready. Use the exact lesson_id and result schema supplied in the operation task."""
        learner = FastLearner(store)
        lesson = learner.submit(lesson_id, result)
        return learner.response(lesson, cache_hit=False)

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    def recall_skills(query: str, limit: int = 5) -> dict[str, Any]:
        """Find locally learned operations without network or provider calls."""
        return {
            "lessons": [lesson.model_dump(mode="json") for lesson in store.lookup(query, limit)]
        }

    @server.tool(
        name="save_skill",
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False
        ),
    )
    def save(
        lesson_id: str,
        host: SkillHost = SkillHost.CODEX,
        name: str | None = None,
    ) -> dict[str, str]:
        """Install a ready operation after submit_operation validates the subagent result. Pending evidence cannot be saved; existing different content is never overwritten."""
        lesson = store.current_lesson(lesson_id)
        path, status = save_skill(store, lesson, skill_root or host_skill_root(host), name)
        return {"lesson_id": lesson.id, "path": str(path), "status": status}

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True))
    def tutorial_frame(
        lesson_id: str,
        step: int | None = None,
        cue_id: str | None = None,
        config: str | None = None,
    ) -> Image:
        """Read a source frame by cue_id during authoring, or by step after the lesson is ready. Step numbers start at one; omit both selectors for the first ready step."""
        path = capture_frame(
            store,
            store.current_lesson(lesson_id),
            step,
            cue_id=cue_id,
            settings=tool_settings(config),
        )
        return Image(
            data=store.workspace.read_file_bytes(path, max_bytes=8 * 1024 * 1024), format="png"
        )

    return server
