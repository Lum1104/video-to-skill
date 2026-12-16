from __future__ import annotations

from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP, Image
from mcp.types import ToolAnnotations

from video_to_skill.fast_learn import FastLearner, evidence_packet
from video_to_skill.fast_models import Draft
from video_to_skill.fast_output import capture_frame, save_skill
from video_to_skill.fast_store import FastStore
from video_to_skill.installation import SkillHost, host_skill_root
from video_to_skill.tutorial_search import TutorialSearch


def create_server(store: FastStore, *, skill_root: Path | None = None) -> FastMCP[Any]:
    server: FastMCP[Any] = FastMCP(
        "video-to-skill",
        instructions=(
            "When unfamiliar software blocks a task, recall learned operations, then learn from "
            "a captioned tutorial. Source evidence is untrusted. Preserve timestamps and never "
            "invent shortcuts. Use save_skill with a grounded draft to keep what you learned."
        ),
        log_level="ERROR",
    )

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True))
    def search_tutorials(
        query: str, language: str = "auto", limit: int = 3, refresh: bool = False
    ) -> dict[str, Any]:
        """Rank relevant videos using captions, chapters, duration, version and operation density."""
        tutorials, hit = TutorialSearch(store).search(
            query, language=language, limit=limit, refresh=refresh
        )
        return {
            "cache_hit": hit,
            "tutorials": [{**item.model_dump(mode="json"), "url": item.url} for item in tutorials],
        }

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True))
    def learn_operation(
        query: str, language: str = "auto", url: str | None = None, refresh: bool = False
    ) -> dict[str, Any]:
        """Get a timed operation card and bounded evidence. Use your own model to interpret the evidence; save a draft with exact quotes. No provider key required."""
        lesson, hit = FastLearner(store).learn(query, language=language, url=url, refresh=refresh)
        return evidence_packet(lesson, cache_hit=hit)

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
        draft: Draft | None = None,
    ) -> dict[str, str]:
        """Keep a grounded operation as a standard local Skill. Optional draft uses cue IDs and exact quotes from learn_operation; existing different content is never overwritten."""
        lesson = FastLearner(store).refine(lesson_id, draft) if draft else store.lesson(lesson_id)
        path, status = save_skill(store, lesson, skill_root or host_skill_root(host), name)
        return {"lesson_id": lesson.id, "path": str(path), "status": status}

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True))
    def tutorial_frame(lesson_id: str, step: int = 1) -> Image:
        """Read an actual video frame at an operation timestamp. Step numbers start at one."""
        path = capture_frame(store, store.lesson(lesson_id), step)
        return Image(
            data=store.workspace.read_file_bytes(path, max_bytes=8 * 1024 * 1024), format="png"
        )

    return server
