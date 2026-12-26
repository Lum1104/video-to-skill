from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from video_to_skill.fast_models import Claim, Cue, Draft, Lesson, Step, Tutorial
from video_to_skill.fast_output import _provenance, capture_frame, frame_key, markdown, render_hud
from video_to_skill.fast_store import FastStore
from video_to_skill.generation import _timestamp_url
from video_to_skill.utils import timestamp_url


def _lesson(page: int = 1, cid: int = 427178148) -> Lesson:
    tutorial = Tutorial(
        video_id="BV1vL411G7N7",
        source_platform="bilibili",
        avid="BV1vL411G7N7",
        cid=cid,
        page=page,
        title="如何为你的B站视频添加进度条分段",
        creator="爱喝咖啡的当麻",
        duration=669.482,
        language="zh",
        automatic=False,
        caption_origin="imported-caption",
    )
    cue = Cue(id="cue-1", start=1, end=2, text="测试导入字幕: 选择进度条。")
    return Lesson(
        id="1" * 32,
        query="添加视频进度条",
        tutorial=tutorial,
        cues=[cue],
        draft=Draft(steps=[Step(action=Claim(text=cue.text, cue_id=cue.id, quote=cue.text))]),
        mode="host",
        created_at=1,
    )


def test_bilibili_part_links_and_frame_keys(tmp_path: Path) -> None:
    store = FastStore(tmp_path / "fast")
    first = _lesson()
    second = _lesson(page=2, cid=427178149)
    assert frame_key(store, first, 1) != frame_key(store, second, 1)
    link = "https://www.bilibili.com/video/BV1vL411G7N7?p=2&t=1"
    assert link in markdown(second)
    hud = render_hud(store, second, frames=False)
    assert link.replace("&", "&amp;") in hud.read_text()
    assert timestamp_url(second.tutorial.url, 1) == _timestamp_url(second.tutorial.url, 1) == link


@pytest.mark.parametrize(
    "address",
    ["https://bilibili.com.evil.example/video/BV1vL411G7N7", "https://notb23.tv/video"],
)
def test_timestamp_links_do_not_match_unrelated_domains(address: str) -> None:
    assert timestamp_url(address, 12) == address


@pytest.mark.parametrize("origin", ["manual-caption", "auto-caption", "asr", "imported-caption"])
def test_export_preserves_caption_origin(tmp_path: Path, origin: str) -> None:
    lesson = _lesson()
    lesson = lesson.model_copy(
        update={"tutorial": lesson.tutorial.model_copy(update={"caption_origin": origin})}
    )
    assert f"Caption source: {origin}." in markdown(lesson)
    document = render_hud(FastStore(tmp_path / "fast"), lesson, frames=False).read_text()
    assert f"Caption source: {origin}" in document
    provenance = _provenance(lesson)
    assert provenance["sources"][0]["caption_origin"] == origin
    assert provenance["sources"][0]["caption_language"] == "zh"


def test_capture_frame_decodes_local_bilibili_media(tmp_path: Path) -> None:
    source = tmp_path / "test-pattern.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=128x72:r=5:d=3",
            "-an",
            "-c:v",
            "mpeg4",
            str(source),
        ],
        check=True,
        timeout=20,
    )
    store = FastStore(tmp_path / "fast")
    lesson = _lesson(page=2)
    image_path = capture_frame(store, lesson, 1, media=source)
    with Image.open(image_path) as picture:
        assert picture.size == (128, 72)
    evidence = json.loads((image_path.parent / "evidence.json").read_text())
    assert evidence["timestamp"] == 1.5
    assert evidence["source_identity"] == lesson.tutorial.cache_identity
    assert evidence["url"].endswith("?p=2")
    assert capture_frame(store, lesson, 1) == image_path
