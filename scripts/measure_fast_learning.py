from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from playwright.sync_api import sync_playwright

from video_to_skill.fast_learn import FastLearner
from video_to_skill.fast_output import render_hud, save_skill
from video_to_skill.fast_store import FastStore


def snapshot(hud: Path, output: Path, chrome: str) -> dict[str, Any]:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=chrome, headless=True)
        page = browser.new_page(viewport={"width": 1920, "height": 1080}, device_scale_factor=1)
        page.goto(hud.as_uri())
        page.locator("img").first.wait_for()
        page.screenshot(path=str(output / "hud.png"), full_page=True)
        box = page.locator("article:has(> .keycaps)").first.bounding_box()
        assert box is not None
        page.screenshot(
            path=str(output / "operation.png"),
            full_page=True,
            clip={
                "x": box["x"] - 20,
                "y": box["y"] - 20,
                "width": box["width"] + 40,
                "height": box["height"] + 40,
            },
        )
        page.locator("img").first.screenshot(path=str(output / "video-frame.png"))
        layout: dict[str, Any] = page.evaluate(
            """() => ({width:innerWidth,scrollWidth:document.documentElement.scrollWidth,folded:document.querySelectorAll('details').length,images:[...document.images].map(i=>({loaded:i.complete&&i.naturalWidth>0,width:i.naturalWidth,height:i.naturalHeight}))})"""
        )
        assert layout["width"] == layout["scrollWidth"] and not layout["folded"]
        assert all(image["loaded"] for image in layout["images"])
        layout["responsive_widths"] = []
        for width in (390, 1024):
            page.set_viewport_size({"width": width, "height": 1080})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            layout["responsive_widths"].append(width)
        browser.close()
    return layout


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("query")
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--chrome", required=True)
    parser.add_argument("--snapshot-only", action="store_true")
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    if args.snapshot_only:
        receipt_path = args.output / "measurement.json"
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        store = FastStore(args.cache)
        lesson = store.current_lesson(receipt["lesson_id"])
        assert lesson.query == args.query == receipt["query"]
        receipt["layout"] = snapshot(render_hud(store, lesson), args.output, args.chrome)
        receipt["snapshot_at"] = datetime.now(UTC).isoformat()
        receipt_path.write_text(
            json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        return
    if args.cache.exists() and not args.resume:
        raise ValueError("Use a new cache directory for a first-use measurement")
    args.output.mkdir(parents=True, exist_ok=True)
    store = FastStore(args.cache)
    learner = FastLearner(store)
    acquisition_path = store.root / "acquisition.json"
    if not args.resume:
        started = time.perf_counter()
        lesson, hit = learner.learn(args.query, language="en")
        cold = time.perf_counter() - started
        assert not hit
        store.workspace.write_json(
            acquisition_path,
            {"query": args.query, "lesson_id": lesson.id, "acquisition_seconds": cold},
            overwrite=False,
        )
        print(json.dumps(learner.response(lesson, cache_hit=False), ensure_ascii=False, indent=2))
        return
    acquisition = json.loads(store.workspace.read_file_bytes(acquisition_path, max_bytes=4096))
    if acquisition["query"] != args.query:
        raise ValueError("Resume query must match the measured acquisition")
    lesson = store.current_lesson(acquisition["lesson_id"])
    lesson.require_draft()
    cold = acquisition["acquisition_seconds"]
    started = time.perf_counter()
    hud = render_hud(store, lesson)
    frame_seconds = time.perf_counter() - started
    installed, status = save_skill(store, lesson, store.root / "installed-skills")
    samples = []
    for _ in range(50):
        started = time.perf_counter()
        recalled, hit = learner.learn(args.query, language="en")
        assert hit and recalled.id == lesson.id
        samples.append(time.perf_counter() - started)
    started = time.perf_counter()
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "video_to_skill",
            "learn",
            args.query,
            "--language",
            "en",
            "--cache",
            str(store.root),
            "--json",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    cli_seconds = time.perf_counter() - started
    assert json.loads(result.stdout)["cache_hit"]
    layout = snapshot(hud, args.output, args.chrome)
    receipt = {
        "measured_at": datetime.now(UTC).isoformat(),
        "query": args.query,
        "video_url": lesson.tutorial.url,
        "title": lesson.tutorial.title,
        "creator": lesson.tutorial.creator,
        "duration_seconds": lesson.tutorial.duration,
        "caption_language": lesson.tutorial.language,
        "automatic_captions": lesson.tutorial.automatic,
        "lesson_id": lesson.id,
        "cold_seconds": round(cold, 3),
        "cold_scope": "Tutorial search and evidence acquisition; native subagent authoring is excluded",
        "authoring": "Native host subagent; duration is not measured by this script",
        "frames_seconds": round(frame_seconds, 3),
        "warm_median_seconds": round(statistics.median(samples), 6),
        "warm_min_seconds": round(min(samples), 6),
        "warm_samples": len(samples),
        "cli_seconds": round(cli_seconds, 3),
        "cache_hit": hit,
        "installation_status": status,
        "skill_name": installed.name,
        "layout": layout,
        "baseline": "Illustrated scenario, not a measured Skydive session",
    }
    (args.output / "measurement.json").write_text(
        json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(receipt, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
