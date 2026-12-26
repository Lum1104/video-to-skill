from concurrent.futures import CancelledError, ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest

from video_to_skill.pipeline import _SourceStopSignal


def test_bilibili_failure_cancels_queued_sources_before_they_start(tmp_path: Path) -> None:
    stop_signal = _SourceStopSignal()
    release_failure = Event()

    def failing_source() -> None:
        assert release_failure.wait(timeout=5)
        (tmp_path / "missing-source").read_bytes()

    def queued_source() -> None:
        stop_signal.check()
        (tmp_path / "unexpected-acquisition").write_text("started", encoding="utf-8")

    with ThreadPoolExecutor(max_workers=1) as executor:
        failed = executor.submit(failing_source)
        stop_signal.register(failed, stop_on_error=True)
        queued = [executor.submit(queued_source) for _ in range(3)]
        for future in queued:
            stop_signal.register(future, stop_on_error=True)
        release_failure.set()
        with pytest.raises(FileNotFoundError):
            failed.result(timeout=5)
        assert stop_signal.event.wait(timeout=5)
        for future in queued:
            with pytest.raises(CancelledError):
                future.result(timeout=5)
            assert future.cancelled()
    assert not (tmp_path / "unexpected-acquisition").exists()
    with pytest.raises(CancelledError):
        stop_signal.check()


def test_bilibili_failure_allows_running_source_cleanup(tmp_path: Path) -> None:
    stop_signal = _SourceStopSignal()
    running_started = Event()
    release_running = Event()
    release_failure = Event()

    def running_source() -> None:
        stop_signal.check()
        running_started.set()
        assert release_running.wait(timeout=5)
        (tmp_path / "finished-cleanup").write_text("finished", encoding="utf-8")

    def failing_source() -> None:
        assert release_failure.wait(timeout=5)
        (tmp_path / "missing-source").read_bytes()

    def queued_source() -> None:
        stop_signal.check()
        (tmp_path / "unexpected-acquisition").write_text("started", encoding="utf-8")

    with ThreadPoolExecutor(max_workers=2) as executor:
        running = executor.submit(running_source)
        stop_signal.register(running, stop_on_error=True)
        assert running_started.wait(timeout=5)
        failed = executor.submit(failing_source)
        stop_signal.register(failed, stop_on_error=True)
        queued = executor.submit(queued_source)
        stop_signal.register(queued, stop_on_error=True)
        release_failure.set()
        with pytest.raises(FileNotFoundError):
            failed.result(timeout=5)
        assert stop_signal.event.wait(timeout=5)
        with pytest.raises(CancelledError):
            queued.result(timeout=5)
        assert not running.cancelled()
        release_running.set()
        running.result(timeout=5)
    assert (tmp_path / "finished-cleanup").read_text(encoding="utf-8") == "finished"
    assert not (tmp_path / "unexpected-acquisition").exists()


def test_non_bilibili_failure_preserves_queued_execution(tmp_path: Path) -> None:
    stop_signal = _SourceStopSignal()

    def failing_source() -> None:
        (tmp_path / "missing-source").read_bytes()

    def following_source() -> None:
        stop_signal.check()
        (tmp_path / "next-acquisition").write_text("started", encoding="utf-8")

    with ThreadPoolExecutor(max_workers=1) as executor:
        failed = executor.submit(failing_source)
        stop_signal.register(failed, stop_on_error=False)
        following = executor.submit(following_source)
        stop_signal.register(following, stop_on_error=False)
        with pytest.raises(FileNotFoundError):
            failed.result(timeout=5)
        following.result(timeout=5)
    assert not stop_signal.event.is_set()
    assert (tmp_path / "next-acquisition").read_text(encoding="utf-8") == "started"


def test_bilibili_resume_reuses_completed_part_after_sibling_failure(tmp_path: Path) -> None:
    from video_to_skill.config import Settings
    from video_to_skill.errors import SourceError
    from video_to_skill.models import (
        CaptionTrack,
        MaterializedSource,
        SourceDescriptor,
        SourceKind,
        SourcePlatform,
    )
    from video_to_skill.pipeline import extract_sources
    from video_to_skill.sources import SourceAdapter, SourceRegistry

    class TwoPartBilibiliAdapter(SourceAdapter):
        platform = SourcePlatform.BILIBILI

        def __init__(self) -> None:
            self.fail_second = True
            self.materialize_calls: list[str] = []

        def accepts(self, locator: str) -> bool:
            return locator == "https://www.bilibili.com/video/BV1qW411b7tz"

        def inspect(self, locator: str, settings: Settings) -> list[SourceDescriptor]:
            del locator, settings
            return [
                SourceDescriptor(
                    id="bilibili-cid1001",
                    platform=SourcePlatform.BILIBILI,
                    kind=SourceKind.COURSE,
                    locator="https://www.bilibili.com/video/BV1qW411b7tz?p=1",
                    canonical_url="https://www.bilibili.com/video/BV1qW411b7tz?p=1",
                    title="课程 — 第一节",
                    duration=120,
                    playlist_index=1,
                    inspection_captions=(),
                    metadata={"caption_status": "uninspected"},
                ),
                SourceDescriptor(
                    id="bilibili-cid1002",
                    platform=SourcePlatform.BILIBILI,
                    kind=SourceKind.COURSE,
                    locator="https://www.bilibili.com/video/BV1qW411b7tz?p=2",
                    canonical_url="https://www.bilibili.com/video/BV1qW411b7tz?p=2",
                    title="课程 — 第二节",
                    duration=120,
                    playlist_index=2,
                    inspection_captions=(),
                    metadata={"caption_status": "uninspected"},
                ),
            ]

        def materialize(
            self,
            source: SourceDescriptor,
            destination: Path,
            settings: Settings,
            *,
            need_media: bool,
        ) -> MaterializedSource:
            del settings, need_media
            self.materialize_calls.append(source.id)
            if source.id == "bilibili-cid1002" and self.fail_second:
                raise SourceError("Simulated Bilibili acquisition error on part 2")
            destination.mkdir(parents=True, exist_ok=True)
            caption = destination / "captions.ai-zh.srt"
            caption.write_text(
                "1\n00:00:00,000 --> 00:01:00,000\n打开设置面板选择材质选项并确认参数。\n\n"
                "2\n00:01:00,000 --> 00:02:00,000\n保存设置并查看实时渲染预览结果。\n",
                encoding="utf-8",
            )
            source.language = "zh"
            source.captions = [
                CaptionTrack(
                    language="zh",
                    raw_language="ai-zh",
                    extension="srt",
                    automatic=True,
                    filename=caption.name,
                )
            ]
            source.metadata["caption_status"] = "available"
            source.metadata["caption_request"] = "auto"
            source.metadata["bilibili_requires_asr"] = False
            return MaterializedSource(
                source=source,
                directory=destination,
                caption_paths=[caption],
                content_hash=f"hash-{source.id}",
            )

    adapter = TwoPartBilibiliAdapter()
    settings = Settings(
        cache_root=tmp_path / "cache",
        visual_profile="transcript",
        max_workers=1,
    )
    workspace_path = tmp_path / "workspace"
    with pytest.raises(SourceError, match="part 2"):
        extract_sources(
            ["https://www.bilibili.com/video/BV1qW411b7tz"],
            settings,
            workspace_path=workspace_path,
            registry=SourceRegistry([adapter]),
        )
    assert adapter.materialize_calls == ["bilibili-cid1001", "bilibili-cid1002"]

    adapter.fail_second = False
    workspace, _ = extract_sources(
        ["https://www.bilibili.com/video/BV1qW411b7tz"],
        settings,
        workspace_path=workspace_path,
        registry=SourceRegistry([adapter]),
    )
    # Part 1 must reuse its completed acquisition stage; only part 2 is acquired on resume.
    assert adapter.materialize_calls == ["bilibili-cid1001", "bilibili-cid1002", "bilibili-cid1002"]
    assert [item.id for item in workspace.list_sources()] == [
        "bilibili-cid1001",
        "bilibili-cid1002",
    ]
