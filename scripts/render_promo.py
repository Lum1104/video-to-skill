from __future__ import annotations

import argparse
import base64
import json
import subprocess
from pathlib import Path
from typing import Any

from playwright.sync_api import Page, sync_playwright

WIDTH, HEIGHT, FPS, SECONDS = 1920, 1080, 30, 30
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
ASSETS = ("hud.png", "video-frame.png")


def film_document(assets: Path) -> str:
    data = json.loads((assets / "measurement.json").read_text(encoding="utf-8"))
    data["images"] = {
        name: "data:image/png;base64," + base64.b64encode((assets / name).read_bytes()).decode()
        for name in ASSETS
    }
    source = Path(__file__).parent / "promo"
    return (
        (source / "film.html")
        .read_text(encoding="utf-8")
        .replace("__STYLE__", (source / "film.css").read_text(encoding="utf-8"))
        .replace("__TIMELINE__", (source / "timeline.js").read_text(encoding="utf-8"))
        .replace("__DATA__", json.dumps(data, ensure_ascii=False).replace("<", "\\u003c"))
    )


def seek(page: Page, second: float | str) -> None:
    page.evaluate("time => window.seek(time)", second)
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => resolve()))")


def check_layout(page: Page) -> list[str]:
    return list(
        page.evaluate("""() => [...document.querySelectorAll('h1,h2,h3,code,.hosts,.measurement-note,.outro-note')]
      .filter(el => getComputedStyle(el).visibility === 'visible')
      .filter(el => {const r=el.getBoundingClientRect(); return r.left < 0 || r.top < 0 || r.right > 1921 || r.bottom > 1081 || el.scrollWidth > el.clientWidth+1 && el.clientWidth > 0;})
      .map(el => el.textContent)""")
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--assets", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--review", type=Path, required=True)
    parser.add_argument("--chrome", default=CHROME)
    parser.add_argument("--stills-only", action="store_true")
    parser.add_argument("--hero", type=Path, default=Path("docs/video2skill-apple-hero.png"))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    args.review.mkdir(parents=True, exist_ok=True)
    document = args.review / "film.html"
    document.write_text(film_document(args.assets), encoding="utf-8")
    report: dict[str, Any] = {"width": WIDTH, "height": HEIGHT, "fps": FPS, "seconds": SECONDS}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=args.chrome, headless=True)
        page = browser.new_page(viewport={"width": WIDTH, "height": HEIGHT}, device_scale_factor=1)
        page.goto(document.resolve().as_uri())
        page.evaluate("() => document.fonts.ready")
        page.evaluate("() => Promise.all([...document.images].map(image => image.decode()))")
        # 系统字体由 Chrome 实际排版, 记录使用的字体而不是推测 CSS 的结果。
        client = page.context.new_cdp_session(page)
        client.send("DOM.enable")
        client.send("CSS.enable")
        root = client.send("DOM.getDocument")["root"]["nodeId"]
        node = client.send("DOM.querySelector", {"nodeId": root, "selector": ".intro-copy h1"})[
            "nodeId"
        ]
        seek(page, 2)
        report["fonts"] = client.send("CSS.getPlatformFontsForNode", {"nodeId": node})["fonts"]
        assert report["fonts"], "Chrome did not report rendered fonts"
        for second in (2, 5, 9, 13, 15, 18, 21, 24, 28):
            seek(page, second)
            assert not check_layout(page), check_layout(page)
            page.screenshot(path=str(args.review / f"design-{second:02d}.png"))
        seek(page, "hero")
        assert not check_layout(page), check_layout(page)
        page.screenshot(path=str(args.hero))
        seek(page, 29)
        page.screenshot(path=str(args.output / "poster.jpg"), type="jpeg", quality=96)
        page.screenshot(path=str(args.output / "overview.png"))
        if not args.stills_only:
            target = args.output / "video-to-skill.mp4"
            with subprocess.Popen(
                [
                    "ffmpeg",
                    "-y",
                    "-v",
                    "error",
                    "-f",
                    "image2pipe",
                    "-vcodec",
                    "png",
                    "-framerate",
                    str(FPS),
                    "-i",
                    "pipe:0",
                    "-an",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "medium",
                    "-crf",
                    "17",
                    "-pix_fmt",
                    "yuv420p",
                    "-movflags",
                    "+faststart",
                    str(target),
                ],
                stdin=subprocess.PIPE,
            ) as process:
                assert process.stdin
                # 逐帧设置动画时间, 渲染速度不会改变成片的节奏。
                for index in range(SECONDS * FPS):
                    seek(page, index / FPS)
                    process.stdin.write(page.screenshot(type="png"))
                    if index % (FPS * 5) == 0:
                        print(f"Rendered {index // FPS}/{SECONDS} seconds", flush=True)
                process.stdin.close()
                if process.wait() != 0:
                    raise RuntimeError("FFmpeg encoding failed")
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-v",
                    "error",
                    "-i",
                    str(target),
                    "-vf",
                    "fps=1/3",
                    str(args.review / "verified-%02d.png"),
                ],
                check=True,
            )
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-v",
                    "error",
                    "-ss",
                    "14.5",
                    "-t",
                    "5",
                    "-i",
                    str(target),
                    "-filter_complex",
                    "fps=15,scale=800:-1:flags=lanczos,split[a][b];[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=sierra2_4a:diff_mode=rectangle",
                    "-loop",
                    "0",
                    str(args.output / "preview.gif"),
                ],
                check=True,
            )
            probe = subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_entries",
                    "stream=codec_name,width,height,r_frame_rate,nb_frames:format=duration,size",
                    "-of",
                    "json",
                    str(target),
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            report["video"] = json.loads(probe.stdout)
            stream = report["video"]["streams"][0]
            assert (
                stream["width"],
                stream["height"],
                stream["r_frame_rate"],
                stream["nb_frames"],
            ) == (WIDTH, HEIGHT, "30/1", "900")
            assert float(report["video"]["format"]["duration"]) == SECONDS
        browser.close()
    (args.review / "render-report.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    print("Browser rendering complete", flush=True)


if __name__ == "__main__":
    main()
