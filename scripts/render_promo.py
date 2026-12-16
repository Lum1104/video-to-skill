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
MONO_FONT = Path(
    "/System/Applications/Utilities/Terminal.app/Contents/Resources/Fonts/SF-Mono-Regular.otf"
)


def film_document(assets: Path) -> str:
    data = json.loads((assets / "measurement.json").read_text(encoding="utf-8"))
    data["images"] = {
        name: "data:image/png;base64," + base64.b64encode((assets / name).read_bytes()).decode()
        for name in ASSETS
    }
    source = Path(__file__).parent / "promo"
    # 字体只嵌入本机的临时渲染页面, 不把系统字体文件加入仓库。
    mono = base64.b64encode(MONO_FONT.read_bytes()).decode()
    style = (
        '@font-face {font-family: "SF Mono"; src: url(data:font/otf;base64,'
        + mono
        + ') format("opentype"); font-weight: 400;}'
        + (source / "film.css").read_text(encoding="utf-8")
    )
    return (
        (source / "film.html")
        .read_text(encoding="utf-8")
        .replace("__STYLE__", style)
        .replace("__TIMELINE__", (source / "timeline.js").read_text(encoding="utf-8"))
        .replace("__DATA__", json.dumps(data, ensure_ascii=False).replace("<", "\\u003c"))
    )


def seek(page: Page, second: float | str) -> None:
    page.evaluate("time => window.seek(time)", second)
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => resolve()))")


def check_layout(page: Page) -> list[str]:
    return list(
        page.evaluate("""() => {
          const issues = [];
          const walker = document.createTreeWalker(document.querySelector('#stage'), NodeFilter.SHOW_TEXT);
          while (walker.nextNode()) {
            const node = walker.currentNode, el = node.parentElement;
            if (!node.textContent.trim() || getComputedStyle(el).visibility !== 'visible') continue;
            const range = document.createRange(); range.selectNodeContents(node);
            for (const rect of range.getClientRects()) {
              if (rect.left < -1 || rect.top < -1 || rect.right > 1921 || rect.bottom > 1081) issues.push(node.textContent);
              const container = el.closest('.tile,.titlebar,.status-list > div,.install,.hero-flow > div,.terminal-input,.mac-window,.saved-pill');
              if (container) {
                const bounds = container.getBoundingClientRect();
                if (rect.left < bounds.left-1 || rect.right > bounds.right+1 || rect.top < bounds.top-1 || rect.bottom > bounds.bottom+1) issues.push(node.textContent);
              }
            }
          }
          for (const bar of document.querySelectorAll('.titlebar')) {
            if (getComputedStyle(bar).visibility !== 'visible') continue;
            if (bar.lastElementChild.getBoundingClientRect().left < bar.firstElementChild.getBoundingClientRect().right+16) issues.push(bar.textContent);
          }
          return [...new Set(issues)];
        }""")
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
        report["fonts"] = {}
        for selector, second in (
            (".intro-copy h1", 2),
            (".intro-copy p", 2),
            (".install code", 29),
        ):
            seek(page, second)
            node = client.send("DOM.querySelector", {"nodeId": root, "selector": selector})[
                "nodeId"
            ]
            fonts = client.send("CSS.getPlatformFontsForNode", {"nodeId": node})["fonts"]
            assert fonts, "Chrome did not report rendered fonts"
            assert all("SF" in font["postScriptName"] for font in fonts), fonts
            report["fonts"][selector] = fonts
        assert not page.evaluate(r"() => /\p{Script=Han}/u.test(document.body.textContent)")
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
                    "-f",
                    "lavfi",
                    "-i",
                    "anullsrc=r=48000:cl=stereo",
                    "-map",
                    "0:v:0",
                    "-map",
                    "1:a:0",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "medium",
                    "-crf",
                    "17",
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "32k",
                    "-t",
                    str(SECONDS),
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
                    "trace",
                    "-show_entries",
                    "stream=codec_type,codec_name,profile,width,height,pix_fmt,r_frame_rate,nb_frames,duration,sample_rate,channels:format=duration,size",
                    "-of",
                    "json",
                    str(target),
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            report["video"] = json.loads(probe.stdout)
            streams = report["video"]["streams"]
            stream = next(item for item in streams if item["codec_type"] == "video")
            assert (
                stream["width"],
                stream["height"],
                stream["r_frame_rate"],
                stream["nb_frames"],
            ) == (WIDTH, HEIGHT, "30/1", "900")
            assert stream["codec_name"] == "h264" and stream["pix_fmt"] == "yuv420p"
            audio = next(item for item in streams if item["codec_type"] == "audio")
            assert (
                audio["codec_name"],
                audio["profile"],
                audio["sample_rate"],
                audio["channels"],
            ) == ("aac", "LC", "48000", 2)
            assert float(audio["duration"]) == float(stream["duration"]) == SECONDS
            assert float(report["video"]["format"]["duration"]) == SECONDS
            # 使用 FFprobe 的容器读取记录检查索引位置。
            report["faststart"] = (
                0 <= probe.stderr.find("type:'moov'") < probe.stderr.find("type:'mdat'")
            )
            assert report["faststart"], "MP4 metadata must precede media data"
        browser.close()
    (args.review / "render-report.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    print("Browser rendering complete", flush=True)


if __name__ == "__main__":
    main()
