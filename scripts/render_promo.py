from __future__ import annotations

import argparse
import json
import math
import subprocess
from pathlib import Path

from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

WIDTH, HEIGHT, FPS, SECONDS = 1920, 1080, 30, 30
BASE, PANEL, INK, MUTED = "#0d2036", "#18334e", "#eaf3fa", "#9eb4c9"
BLUE, GOLD, GREEN, RED = "#9fd5ff", "#ffdb72", "#8ce2c3", "#ffb9a7"


class Film:
    def __init__(self, assets: Path, font: Path):
        self.font_path = font
        self.data = json.loads((assets / "measurement.json").read_text(encoding="utf-8"))
        self.hud = Image.open(assets / "hud.png").convert("RGB")
        self.video_frame = Image.open(assets / "video-frame.png").convert("RGB")
        self.text_used: set[str] = set()
        self.fonts: dict[int, ImageFont.FreeTypeFont] = {}

    def font(self, size: int) -> ImageFont.FreeTypeFont:
        if size not in self.fonts:
            self.fonts[size] = ImageFont.truetype(str(self.font_path), size)
        return self.fonts[size]

    def text(
        self,
        draw: ImageDraw.ImageDraw,
        xy: tuple[float, float],
        value: str,
        size: int = 36,
        color: str = INK,
        max_width: int = 1760,
    ) -> int:
        self.text_used.update(value)
        lines: list[str] = []
        for paragraph in value.split("\n"):
            line = ""
            for char in paragraph:
                if draw.textlength(line + char, font=self.font(size)) > max_width:
                    lines.append(line)
                    line = char
                else:
                    line += char
            lines.append(line)
        x, y = xy
        for line in lines:
            if y + size * 1.35 > HEIGHT - 20:
                raise ValueError("Text exceeds the video frame")
            draw.text((x, y), line, font=self.font(size), fill=color)
            y += size * 1.35
        return round(y)

    @staticmethod
    def ease(value: float) -> float:
        value = max(0, min(1, value))
        return value * value * (3 - 2 * value)

    def paste_fit(
        self, image: Image.Image, source: Image.Image, box: tuple[int, int, int, int]
    ) -> None:
        left, top, right, bottom = box
        resized = ImageOps.contain(source, (right - left, bottom - top), Image.Resampling.LANCZOS)
        image.paste(resized, (left + (right - left - resized.width) // 2, top))

    def frame(self, time: float) -> Image.Image:
        current = self.scene(time)
        for boundary in (4, 14, 22, 25):
            if boundary <= time < boundary + 0.35:
                return Image.blend(
                    self.scene(boundary - 1 / FPS),
                    current,
                    self.ease((time - boundary) / 0.35),
                )
        return current

    def scene(self, time: float) -> Image.Image:
        image = Image.new("RGB", (WIDTH, HEIGHT), BASE)
        draw = ImageDraw.Draw(image)
        self.text(draw, (72, 36), "video-to-skill", 27, BLUE)
        draw.line((72, 88, 1848, 88), fill="#34536e", width=2)
        if time < 4:
            offset = round(35 * (1 - self.ease(time / 0.7)))
            self.text(draw, (112, 210 + offset), "当 Skydive 遇到不会的操作", 68)
            self.text(draw, (112, 330 + offset), "打开 YouTube，看完 15 分钟教程？", 58, BLUE)
            self.text(draw, (116, 515), "眼前只差一个快捷键。手里的任务却停了下来。", 36, MUTED)
            draw.rounded_rectangle((112, 690, 1808, 845), radius=14, fill=PANEL)
            self.text(draw, (150, 735), "把视频里的操作，变成随时能用的技能。", 49, GOLD)
        elif time < 14:
            self.text(draw, (90, 120), "同一个问题：Blender 如何倒角？", 48)
            draw.rounded_rectangle((72, 220, 930, 962), radius=12, fill=PANEL)
            draw.rounded_rectangle((966, 220, 1848, 962), radius=12, fill=PANEL)
            self.text(draw, (104, 248), "浏览器看教程", 34, RED)
            self.text(draw, (1000, 248), "video-to-skill learn", 34, GREEN)
            self.text(draw, (104, 302), "情景示意 · 非 Skydive 实测", 23, MUTED)
            self.text(draw, (1000, 302), "本机真实 YouTube 运行记录", 23, MUTED)
            if time < 7:
                self.text(
                    draw, (126, 440), f"广告还剩 {max(1, 15 - int((time - 4) * 4))} 秒", 58, RED
                )
                self.text(draw, (126, 550), "操作还没有开始", 32, MUTED)
            else:
                draw.rounded_rectangle((104, 350, 894, 390), radius=8, fill=BASE)
                self.text(draw, (124, 351), "youtube.com / Blender tutorial", 18, MUTED)
                blurred = ImageOps.fit(self.video_frame, (790, 350)).filter(
                    ImageFilter.GaussianBlur(4)
                )
                image.paste(blurred, (104, 375))
                draw = ImageDraw.Draw(image)
                self.text(draw, (130, 520), "菜单在哪里？再拖一下进度条…", 37, INK, 730)
                progress = 0.45 + 0.35 * math.sin(time * 3)
                draw.rectangle((120, 750, 880, 758), fill="#34536e")
                draw.ellipse(
                    (120 + progress * 760 - 8, 741, 120 + progress * 760 + 8, 767), fill=RED
                )
            self.text(draw, (104, 795), "每周 5 小时额度（情景假设）", 21, MUTED)
            draw.rounded_rectangle((104, 836, 896, 847), radius=5, fill=BASE)
            remaining = 1 - 375 / 18000 * self.ease((time - 4) / 9)
            draw.rounded_rectangle((104, 836, 104 + 792 * remaining, 847), radius=5, fill=RED)
            self.text(draw, (104, 865), "观看 6 分 15 秒；没有保存还要再找", 27, RED, 790)
            command = f'video-to-skill learn "{self.data["query"]}" --hud --save codex'
            shown = command[: max(0, min(len(command), int((time - 4) * 25)))]
            self.text(draw, (1000, 386), shown, 26, GOLD, 800)
            entries = [
                (6, "筛选相关视频，检查真实字幕"),
                (8, "保留时间戳和原文依据"),
                (10, f"读取步骤 {self.data['cold_seconds']:.1f} 秒"),
                (12, f"另用 {self.data['frames_seconds']:.1f} 秒取得画面"),
            ]
            for when, line in entries:
                if time >= when:
                    self.text(
                        draw,
                        (1000, 500 + (when - 6) * 51),
                        line,
                        32,
                        GREEN if when == 10 else INK,
                        790,
                    )
            self.text(draw, (1000, 885), "过程加速展示；耗时使用真实记录", 24, MUTED)
        elif time < 22:
            self.text(draw, (72, 117), "真实操作卡：快捷键、菜单和依据直接可见", 44)
            # 按原始比例展示浏览器截图, 缓慢平移查看后续步骤。
            scale = 1776 / self.hud.width
            source_height = min(self.hud.height, round(790 / scale))
            max_scroll = max(0, self.hud.height - source_height)
            scroll = round(max_scroll * self.ease((time - 16) / 5))
            window = self.hud.crop((0, scroll, self.hud.width, scroll + source_height))
            self.paste_fit(image, window, (72, 210, 1848, 1000))
        elif time < 25:
            self.text(draw, (112, 185), "学过一次，保存在本地", 64)
            self.text(draw, (112, 315), "标准 Skill · 可安装到 ~/.agents/skills/", 36, BLUE)
            self.text(
                draw,
                (112, 450),
                f"再次读取：{self.data['warm_median_seconds'] * 1000:.2f} 毫秒",
                76,
                GOLD,
            )
            self.text(draw, (116, 585), "50 次本地调用的中位数", 30, MUTED)
            self.text(draw, (116, 700), "无需重新下载 · 无新增模型调用", 45, GREEN)
            self.text(
                draw,
                (116, 800),
                f"含命令启动的完整调用：{self.data['cli_seconds']:.3f} 秒",
                30,
                MUTED,
            )
        else:
            self.text(draw, (92, 115), "让教程变成下次直接会用的技能", 56)
            columns = (104, 670, 1230)
            for x, label in zip(
                columns, ("同一个操作", "浏览器观看（示意）", "video-to-skill（实测）"), strict=True
            ):
                self.text(draw, (x, 245), label, 30, BLUE, 540)
            rows = [
                (
                    "首次获取操作",
                    "6 分 15 秒",
                    f"{self.data['cold_seconds']:.1f} 秒；画面另计 {self.data['frames_seconds']:.1f} 秒",
                ),
                (
                    "再次使用",
                    "重新查找",
                    f"{self.data['warm_median_seconds'] * 1000:.2f} 毫秒本地读取",
                ),
                ("再次下载 / 模型调用", "取决于使用方式", "均为零"),
                ("保存操作", "需要另行记录", "标准本地 Skill"),
            ]
            for index, row in enumerate(rows):
                y = 332 + index * 85
                draw.line((92, y - 12, 1828, y - 12), fill="#34536e", width=1)
                for col, (x, label) in enumerate(zip(columns, row, strict=True)):
                    self.text(draw, (x, y), label, 31, GREEN if col == 2 else INK, 540)
            self.text(draw, (104, 705), "Skydive / Freefall / Codex / Claude / Cursor", 35, BLUE)
            self.text(
                draw,
                (104, 772),
                "Freefall 通过同一 MCP 宿主连接；Skydive 读取屏幕操作卡",
                24,
                MUTED,
            )
            draw.rounded_rectangle((92, 850, 1828, 965), radius=10, fill=GOLD)
            self.text(
                draw,
                (130, 878),
                "uv tool install git+https://github.com/Lum1104/video-to-skill",
                32,
                BASE,
            )
        draw.rectangle((0, HEIGHT - 7, int(WIDTH * time / SECONDS), HEIGHT), fill=BLUE)
        return image

    def check_font(self) -> None:
        font = TTFont(self.font_path, fontNumber=0)
        supported = set(font.getBestCmap())
        missing = {
            char for char in self.text_used if not char.isspace() and ord(char) not in supported
        }
        font.close()
        if missing:
            raise ValueError(f"Font is missing characters: {sorted(missing)}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--assets", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--font", type=Path, required=True)
    parser.add_argument("--review", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    args.review.mkdir(parents=True, exist_ok=True)
    film = Film(args.assets, args.font)
    for second in (1, 5, 9, 12, 16, 20, 23, 27):
        film.frame(second).save(args.review / f"design-{second:02d}.png")
    film.check_font()
    target = args.output / "video-to-skill.mp4"
    with subprocess.Popen(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            f"{WIDTH}x{HEIGHT}",
            "-r",
            str(FPS),
            "-i",
            "pipe:0",
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "18",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(target),
        ],
        stdin=subprocess.PIPE,
    ) as process:
        assert process.stdin
        for index in range(SECONDS * FPS):
            process.stdin.write(film.frame(index / FPS).tobytes())
        process.stdin.close()
        if process.wait() != 0:
            raise RuntimeError("FFmpeg failed to render the video")
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(target),
            "-vf",
            "fps=1/4",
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
            "14",
            "-t",
            "4",
            "-i",
            str(target),
            "-filter_complex",
            "fps=8,scale=640:-1:flags=lanczos,split[a][b];[a]palettegen[p];[b][p]paletteuse",
            "-loop",
            "0",
            str(args.output / "preview.gif"),
        ],
        check=True,
    )
    film.frame(27).save(args.output / "poster.jpg", quality=92)
    print(target)


if __name__ == "__main__":
    main()
