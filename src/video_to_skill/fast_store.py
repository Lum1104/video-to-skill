from __future__ import annotations

import json
import os
import stat
import time
from pathlib import Path
from typing import Any

from video_to_skill import secure_fs
from video_to_skill.errors import ProcessingError
from video_to_skill.fast_models import Lesson, normalize_query
from video_to_skill.utils import stable_hash
from video_to_skill.workspace import Workspace


class FastStore:
    def __init__(self, root: Path):
        lexical = root.expanduser().absolute()
        if any(path.is_symlink() for path in (lexical, *lexical.parents)):
            raise ProcessingError("Fast cache cannot use symbolic-link directories")
        lexical.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.workspace = Workspace(lexical)
        self.root = self.workspace.root

    def path(self, kind: str, key: str, suffix: str = ".json") -> Path:
        if kind not in {
            "search",
            "lessons",
            "requests",
            "media",
            "packages",
            "hud",
            "tasks",
            "results",
        }:
            raise ProcessingError("Unknown fast cache namespace")
        if len(key) != 32 or any(char not in "0123456789abcdef" for char in key):
            raise ProcessingError("Invalid cache identifier")
        if suffix not in {".json", ".html", ""}:
            raise ProcessingError("Invalid cache file type")
        return self.root / kind / f"{key}{suffix}"

    def read(self, kind: str, key: str) -> Any:
        path = self.path(kind, key)
        if not path.exists() and not path.is_symlink():
            return None
        return json.loads(self.workspace.read_file_bytes(path, max_bytes=2 * 1024 * 1024))

    def write(self, kind: str, key: str, value: Any) -> None:
        self.workspace.write_json(self.path(kind, key), value)

    def validate_artifact(self, path: Path, *, max_bytes: int) -> None:
        with self.workspace._workspace_directory_descriptor(path.parent, create=False) as parent:
            descriptor = secure_fs.open_file(
                path.name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=parent
            )
            try:
                metadata = os.fstat(descriptor)
                if not stat.S_ISREG(metadata.st_mode) or not 0 < metadata.st_size <= max_bytes:
                    raise ProcessingError(
                        "Cached media must be a nonempty regular file within its size limit"
                    )
            finally:
                os.close(descriptor)

    def lesson(self, lesson_id: str) -> Lesson:
        value = self.read("lessons", lesson_id)
        if value is None:
            raise ProcessingError("No learned operation with this identifier")
        lesson = Lesson.model_validate(value)
        identity = lesson.model_dump(exclude={"schema_version", "id", "created_at"})
        if lesson.id != lesson_id or self.key(identity) != lesson_id:
            raise ProcessingError("Cached lesson content does not match its identifier")
        return lesson

    def current_lesson(self, lesson_id: str) -> Lesson:
        visited: set[str] = set()
        while True:
            if lesson_id in visited:
                raise ProcessingError("Operation result references form a cycle")
            visited.add(lesson_id)
            lesson = self.lesson(lesson_id)
            result = self.read("results", lesson_id)
            if result is None:
                return lesson
            submitted = self.lesson(result["lesson_id"])
            if (
                not submitted.ready
                or submitted.query != lesson.query
                or submitted.tutorial != lesson.tutorial
                or submitted.cues != lesson.cues
            ):
                raise ProcessingError("Operation result does not match its source evidence")
            lesson_id = result["lesson_id"]

    def remember(self, lesson: Lesson) -> None:
        existing = self.read("lessons", lesson.id)
        if existing is not None and Lesson.model_validate(existing) != lesson:
            raise ProcessingError("A different lesson already uses this identifier")
        if existing is None:
            self.workspace.write_json(self.path("lessons", lesson.id), lesson, overwrite=False)

    def lookup(self, query: str, limit: int = 5) -> list[Lesson]:
        if not 1 <= limit <= 20:
            raise ProcessingError("Lookup limit must be between 1 and 20")
        normalized = normalize_query(query).casefold()
        terms = set(normalized.split())
        matches: list[tuple[float, Lesson]] = []
        directory = self.root / "lessons"
        if directory.exists():
            self.workspace.ensure_directory(directory)
        for path in directory.glob("*.json"):
            lesson = self.lesson(path.stem)
            if not lesson.ready or self.read("results", lesson.id) is not None:
                continue
            score = (
                1.0
                if normalized == lesson.query.casefold()
                else (len(terms & set(lesson.query.casefold().split())) / len(terms))
            )
            if score >= 0.6:
                matches.append((score, lesson))
        matches.sort(key=lambda item: (item[0], item[1].created_at), reverse=True)
        return [lesson for _, lesson in matches[:limit]]

    def replace_requests(self, original_id: str, refined_id: str) -> None:
        directory = self.root / "requests"
        if directory.exists():
            self.workspace.ensure_directory(directory)
        for path in directory.glob("*.json"):
            request = self.read("requests", path.stem)
            if request["lesson_id"] == original_id:
                self.write("requests", path.stem, {**request, "lesson_id": refined_id})

    @staticmethod
    def key(value: object) -> str:
        return stable_hash({"fast_schema": 1, "value": value})

    @staticmethod
    def fresh(value: dict[str, Any], ttl: float) -> bool:
        age = time.time() - float(value["created_at"])
        return 0 <= age < ttl
