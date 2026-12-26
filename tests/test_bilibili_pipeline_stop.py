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
