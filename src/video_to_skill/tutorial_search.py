from __future__ import annotations

import io
import json
import re
import shutil
import sys
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from datetime import date, datetime
from functools import wraps
from threading import Event
from typing import Any, ParamSpec, TypeVar
from urllib.parse import urlsplit

import httpx
import webvtt

from video_to_skill.errors import ProcessingError, RateLimitedError, VideoToSkillError
from video_to_skill.fast_models import (
    Cue,
    Tutorial,
    TutorialChapter,
    clean_text,
    normalize_query,
    youtube_url,
)
from video_to_skill.fast_store import FastStore
from video_to_skill.utils import run_command

ACTION_WORDS = re.compile(
    r"\b(click|press|select|choose|open|drag|set|enable|disable|type|add|connect|"
    r"switch|change|hold|release|save|render|undo)\b|点击|按下|选择|打开|拖动|设置|输入|添加|连接|切换|撤销",
    re.IGNORECASE,
)
OPERATION_PARAMETERS = frozenset(
    {
        "alpha",
        "amount",
        "angle",
        "brightness",
        "contrast",
        "density",
        "depth",
        "distance",
        "exposure",
        "gain",
        "gamma",
        "height",
        "intensity",
        "ior",
        "metallic",
        "offset",
        "opacity",
        "radius",
        "rotation",
        "roughness",
        "saturation",
        "scale",
        "size",
        "speed",
        "strength",
        "thickness",
        "threshold",
        "tolerance",
        "transmission",
        "value",
        "volume",
        "weight",
        "width",
    }
)

PLATFORMS = {
    "macOS": re.compile(r"\b(mac|macos|mac os|os x|macbook|imac)\b", re.IGNORECASE),
    "Windows": re.compile(r"\b(windows|win ?1[01])\b", re.IGNORECASE),
    "Linux": re.compile(
        r"\b(linux|ubuntu|debian|fedora|arch linux|opensuse|centos|nixos)\b", re.IGNORECASE
    ),
}

CAPTION_TARGET = 3
RATE_LIMIT_MESSAGE = (
    "YouTube is rate limiting this connection (HTTP 429). Stop searching and try again later, "
    "or import the transcript from your browser with import-captions."
)

P = ParamSpec("P")
T = TypeVar("T")


def candidate_result(function: Callable[P, T]) -> Callable[P, T | None]:
    @wraps(function)
    def evaluate(*args: P.args, **kwargs: P.kwargs) -> T | None:
        try:
            return function(*args, **kwargs)
        except RateLimitedError:
            raise
        except (VideoToSkillError, httpx.RequestError, ValueError):
            # 无法取得或验证当前候选的依据时, 排除当前候选。
            return None

    return evaluate


def inspect_candidates(
    entries: list[dict[str, Any]],
    inspect: Callable[[dict[str, Any]], Tutorial | None],
) -> list[Tutorial]:
    stopped = Event()

    def inspect_unless_stopped(entry: dict[str, Any]) -> Tutorial | None:
        if stopped.is_set():
            return None
        return inspect(entry)

    def stop_on_rate_limit(future: Future[Tutorial | None]) -> None:
        if isinstance(future.exception(), RateLimitedError):
            stopped.set()

    with ThreadPoolExecutor(max_workers=2) as workers:
        futures = []
        for entry in entries:
            if stopped.is_set():
                break
            future = workers.submit(inspect_unless_stopped, entry)
            future.add_done_callback(stop_on_rate_limit)
            futures.append(future)
        candidates = []
        for future in as_completed(futures):
            candidate = future.result()
            if candidate is not None:
                candidates.append(candidate)
    return candidates


def ytdlp(arguments: list[str], *, timeout: int = 60) -> str:
    if len(arguments) < 2 or arguments[-2] != "--" or arguments.count("--") != 1:
        raise ProcessingError("YouTube acquisition requires one separated target")
    target = arguments[-1]
    search = re.fullmatch(r"ytsearch([1-8]):(.{3,320})", target)
    if search:
        clean_text(search[2])
        if "://" in search[2]:
            raise ProcessingError("Describe a search problem without URLs")
    elif youtube_url(target) != target:
        raise ProcessingError("YouTube acquisition requires a canonical video URL")
    # 官方目标由上面限制; 代理的 Fake-IP 解析不改变允许访问的域名。
    # 保留父进程环境, 让 yt-dlp 使用用户配置的 HTTP(S) 代理。
    runtime = next((name for name in ("deno", "node") if shutil.which(name)), None)
    if runtime is None:
        raise ProcessingError("YouTube acquisition requires Deno 2.3+ or Node.js 22+ on PATH")
    result = run_command(
        [
            sys.executable,
            "-m",
            "yt_dlp",
            "--ignore-config",
            "--no-plugin-dirs",
            "--js-runtimes",
            runtime,
            "--no-warnings",
            "--no-progress",
            *arguments,
        ],
        timeout=timeout,
        check=False,
    )
    if result.returncode:
        if "HTTP Error 429" in result.stderr:
            raise RateLimitedError(RATE_LIMIT_MESSAGE)
        if "Sign in to confirm" in result.stderr:
            raise ProcessingError(
                f"YouTube requires sign-in for video {target.rsplit('=', 1)[-1] if not search else 'search'}. Use an authorized session with the existing course workflow."
            )
        raise ProcessingError(
            "YouTube acquisition failed. Check network access and update yt-dlp; "
            "fast learning requires publicly accessible captions."
        )
    return result.stdout


def terms(value: str) -> set[str]:
    return set(re.findall(r"[\w.]+", value.casefold())) - {
        "how",
        "to",
        "the",
        "a",
        "in",
        "tutorial",
    }


def platforms(value: str) -> list[str]:
    return [name for name, pattern in PLATFORMS.items() if pattern.search(value)]


def upload_date(value: object) -> date | None:
    try:
        return datetime.strptime(str(value), "%Y%m%d").date()
    except ValueError:
        return None


def preference(query: str, tutorial: Tutorial) -> int:
    """Ranking bonus for recent videos on the requested system; never excludes a video."""
    points = 0
    if tutorial.uploaded:
        age = (date.today() - date.fromisoformat(tutorial.uploaded)).days
        points += 15 if age <= 365 else 10 if age <= 730 else 0
    wanted = set(platforms(query))
    if wanted and tutorial.platforms:
        points += 15 if wanted & set(tutorial.platforms) else -20
    return points


def rank_metadata(query: str, data: dict[str, Any], language: str) -> Tutorial | None:
    video_id = str(data.get("id", ""))
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id) or data.get("is_live"):
        return None
    duration = data.get("duration")
    if not isinstance(duration, (int, float)) or not 20 <= duration <= 7200:
        return None
    title = str(data.get("title", ""))
    versions, title_versions = version_evidence(query, title)
    if versions and title_versions and not versions <= title_versions:
        return None
    query_terms = terms(query)
    relevance = len(query_terms & terms(title)) / max(1, len(query_terms))
    if relevance < 0.35:
        return None
    tracks: list[tuple[bool, str]] = []
    for automatic, key in ((False, "subtitles"), (True, "automatic_captions")):
        for lang, variants in (data.get(key) or {}).items():
            if language != "auto" and lang != language and not lang.startswith(language + "-"):
                continue
            if lang == "live_chat" or not any(item.get("ext") == "vtt" for item in variants):
                continue
            tracks.append((automatic, lang))
    if not tracks:
        return None
    tracks.sort(
        key=lambda item: (
            item[0],
            not item[1].endswith("-orig"),
            item[1] != data.get("language"),
            item[1],
        )
    )
    automatic, selected_language = tracks[0]
    chapters = [
        TutorialChapter(
            title=str(raw["title"]), start=float(raw["start_time"]), end=float(raw["end_time"])
        )
        for raw in (data.get("chapters") or [])[:200]
        if 0 <= raw["start_time"] < raw["end_time"] <= duration
    ]
    reasons = [
        f"Title matches {relevance:.0%} of query terms",
        "Automatic captions" if automatic else "Creator-provided captions",
    ]
    score = relevance * 40 + (5 if automatic else 20)
    if chapters:
        score += 10
        reasons.append(f"{len(chapters)} timestamped chapters")
    if 60 <= duration <= 1200:
        score += 10
        reasons.append("Duration between 1 and 20 minutes")
    if versions and versions <= title_versions:
        score += 10
        reasons.append("Requested version appears in the title")
    uploaded = upload_date(data.get("upload_date"))
    if uploaded is None:
        reasons.append("Upload date unknown")
    elif (date.today() - uploaded).days > 730:
        reasons.append(f"Warning: older than 2 years (uploaded {uploaded.isoformat()})")
    else:
        reasons.append(f"Uploaded {uploaded.isoformat()}")
    shown = platforms(title)
    if not shown:
        shown = platforms(" ".join(map(str, data.get("tags") or [])))
    if not shown:
        shown = platforms(str(data.get("description") or "")[:500])
    wanted = platforms(query)
    if wanted and not shown:
        reasons.append("Operating system not stated")
    elif wanted and not set(wanted) & set(shown):
        reasons.append(f"Warning: made for {' and '.join(shown)}, not {' and '.join(wanted)}")
    return Tutorial(
        video_id=video_id,
        title=title,
        creator=str(data.get("channel") or "Unknown"),
        duration=duration,
        language=selected_language,
        automatic=automatic,
        chapters=chapters,
        score=score,
        reasons=reasons,
        uploaded=uploaded.isoformat() if uploaded else None,
        platforms=shown,
    )


def version_evidence(query: str, title: str) -> tuple[set[str], set[str]]:
    # 操作参数不参与版本筛选; 软件版本可出现在查询和标题的任意位置。
    version = r"\d+(?:\.\d+)+"
    mentions = re.finditer(
        rf"\b(?P<label>[^\W\d_][\w+-]*)\s+(?P<marker>v\s*)?(?P<version>{version})\b",
        query,
        re.IGNORECASE,
    )
    mention = next(
        (
            item
            for item in mentions
            if item["marker"] or item["label"].casefold() not in OPERATION_PARAMETERS
        ),
        None,
    )
    if mention is None:
        return set(), set()
    label = mention["label"]
    if label.casefold() in {"version", "v"}:
        title_pattern = rf"\b[^\W\d_][\w+-]*\s+(?:version\s+|v\s*)?({version})\b"
    else:
        title_pattern = rf"\b{re.escape(label)}\s+(?:version\s+|v\s*)?({version})\b"
    return {mention["version"]}, set(re.findall(title_pattern, title, re.IGNORECASE))


def parse_vtt(content: str, duration: float) -> list[Cue]:
    if len(content.encode("utf-8")) > 2 * 1024 * 1024:
        raise ProcessingError("Caption file exceeds 2 MiB")
    clean_text(content)
    result: list[Cue] = []
    for caption in webvtt.from_buffer(io.StringIO(content), strict=True).captions:
        text = " ".join(caption.text.split())
        start = caption.start_time.in_milliseconds() / 1000
        end = caption.end_time.in_milliseconds() / 1000
        if not text or end <= start:
            continue
        if start >= duration or end > duration + 5:
            raise ProcessingError("Caption timestamps exceed video duration")
        # 自动字幕最后一条可能延长显示数秒; 依据只保留实际视频范围。
        end = min(end, duration)
        if result and start <= result[-1].end + 0.25:
            previous = result[-1]
            if text == previous.text or previous.text.startswith(text):
                previous.end = max(previous.end, end)
                continue
            if text.startswith(previous.text):
                previous.text = text
                previous.end = max(previous.end, end)
                continue
            before, after = previous.text.split(), text.split()
            overlap = next(
                (
                    size
                    for size in range(min(len(before), len(after)), 1, -1)
                    if before[-size:] == after[:size]
                ),
                0,
            )
            joined = " ".join([*before, *after[overlap:]])
            if overlap and end - previous.start <= 12 and len(joined) <= 420:
                previous.text = joined
                previous.end = max(previous.end, end)
                continue
        result.append(Cue(id=f"cue-{len(result) + 1}", start=start, end=end, text=text))
    if not result:
        raise ProcessingError("No usable timed captions")
    return result


TIMESTAMP_LINE = re.compile(r"^\s*(?:(\d{1,2}):)?(\d{1,2}):([0-5]\d)(?:\s+(.*))?$")

SPOKEN_TIME = re.compile(
    r"^\d+ (?:hours?|minutes?|seconds?|Stunden?|Minuten?|Sekunden?)"
    r"(?:, \d+ (?:minutes?|seconds?|Minuten?|Sekunden?))*$"
)


def parse_transcript(content: str, duration: float) -> list[Cue]:
    """Parse WebVTT, or a transcript copied from the video page ("1:05 text" lines)."""
    if len(content.encode("utf-8")) > 2 * 1024 * 1024:
        raise ProcessingError("Caption file exceeds 2 MiB")
    if content.lstrip("\ufeff").startswith("WEBVTT"):
        return parse_vtt(content.lstrip("\ufeff"), duration)
    segments: list[tuple[int, list[str]]] = []
    for line in content.splitlines():
        match = TIMESTAMP_LINE.match(line)
        if match:
            if match[1] is not None and int(match[2]) >= 60:
                raise ProcessingError("Transcript minutes must be less than 60 after hours")
            start = int(match[1] or 0) * 3600 + int(match[2]) * 60 + int(match[3])
            if start >= duration:
                raise ProcessingError("Caption timestamps exceed video duration")
            if segments and start <= segments[-1][0]:
                raise ProcessingError("Transcript timestamps must be strictly increasing")
            segments.append((start, [match[4]] if match[4] else []))
        elif segments and line.strip():
            if not segments[-1][1] and SPOKEN_TIME.fullmatch(line.strip()):
                label_seconds = sum(
                    int(amount)
                    * (
                        3600
                        if unit.startswith(("hour", "Stund"))
                        else 60
                        if unit.startswith(("minute", "Minut"))
                        else 1
                    )
                    for amount, unit in re.findall(r"(\d+) (\w+)", line)
                )
                if label_seconds == segments[-1][0]:
                    continue
            segments[-1][1].append(line.strip())
    spoken = [(start, " ".join(text)) for start, text in segments if text]
    if not spoken:
        raise ProcessingError('No timed transcript lines found; expected lines such as "1:05 text"')

    def stamp(seconds: float) -> str:
        minutes, rest = divmod(seconds, 60)
        hours, minutes = divmod(int(minutes), 60)
        return f"{hours:02d}:{minutes:02d}:{rest:06.3f}"

    blocks = []
    for index, (start, text) in enumerate(spoken):
        if "-->" in text:
            raise ProcessingError("Transcript text contains a WebVTT timing delimiter")
        end = spoken[index + 1][0] if index + 1 < len(spoken) else max(duration, start + 1)
        blocks.append(f"{stamp(start)} --> {stamp(max(end, start + 1))}\n{text}")
    return parse_vtt("WEBVTT\n\n" + "\n\n".join(blocks) + "\n", duration)


def caption_score(cues: list[Cue], duration: float) -> tuple[float, str]:
    covered = 0.0
    last_end = 0.0
    for cue in sorted(cues, key=lambda item: item.start):
        covered += max(0, cue.end - max(cue.start, last_end))
        last_end = max(last_end, cue.end)
    coverage = min(1, covered / duration)
    unique = len({cue.text.casefold() for cue in cues}) / len(cues)
    density = sum(bool(ACTION_WORDS.search(cue.text)) for cue in cues) / len(cues)
    score = 20 * coverage * unique + 20 * min(1, density * 3)
    return score, f"Caption coverage {coverage:.0%}; operation-bearing cues {density:.0%}"


def caption_url(data: dict[str, Any], tutorial: Tutorial) -> str:
    tracks = data.get("automatic_captions" if tutorial.automatic else "subtitles") or {}
    url = next(
        (item["url"] for item in tracks.get(tutorial.language, []) if item.get("ext") == "vtt"),
        "",
    )
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.netloc not in {"www.youtube.com", "youtube.com"}
        or parsed.path != "/api/timedtext"
        or parsed.fragment
    ):
        raise ProcessingError("Caption track must use YouTube's HTTPS timed-text endpoint")
    return str(url)


class TutorialSearch:
    def __init__(self, store: FastStore):
        self.store = store
        self._tracks: dict[tuple[str, str], str] = {}
        self.warnings: list[str] = []

    def _metadata(self, url: str) -> dict[str, Any]:
        # 字幕检查不要求视频格式可下载; 仍然检查实际字幕内容。
        data: dict[str, Any] = json.loads(
            ytdlp(
                [
                    "--dump-single-json",
                    "--skip-download",
                    "--ignore-no-formats-error",
                    "--no-playlist",
                    "--",
                    youtube_url(url),
                ]
            )
        )
        return data

    def inspect(self, query: str, url: str, language: str) -> Tutorial:
        data = self._metadata(url)
        candidate = rank_metadata(query, data, language)
        if candidate is None:
            raise ProcessingError(
                "Video lacks matching timed captions, query relevance, or a suitable duration"
            )
        self._tracks[(candidate.video_id, candidate.language)] = caption_url(data, candidate)
        return candidate

    def captions(self, tutorial: Tutorial, *, refresh: bool = False) -> list[Cue]:
        imported = self.imported_captions(tutorial)
        if imported is not None:
            return imported
        key = self.store.key(["captions", tutorial.video_id, tutorial.language])
        cached = None if refresh else self.store.read("media", key)
        if cached is not None:
            return [Cue.model_validate(item) for item in cached]
        track = self._tracks.get((tutorial.video_id, tutorial.language))
        if track is None:
            track = caption_url(self._metadata(tutorial.url), tutorial)
        # 复用刚取得的字幕地址, 避免再次请求整份视频资料。签名地址不写入缓存。
        content = bytearray()
        with (
            httpx.Client(timeout=30, follow_redirects=False, trust_env=True) as client,
            client.stream("GET", track) as response,
        ):
            if response.status_code == 429:
                raise RateLimitedError(RATE_LIMIT_MESSAGE)
            if response.status_code != 200:
                raise ProcessingError(f"YouTube captions returned HTTP {response.status_code}")
            for chunk in response.iter_bytes():
                content.extend(chunk)
                if len(content) > 2 * 1024 * 1024:
                    raise ProcessingError("Caption file exceeds 2 MiB")
        cues = parse_vtt(content.decode("utf-8-sig"), tutorial.duration)
        self.store.write("media", key, [cue.model_dump(mode="json") for cue in cues])
        return cues

    def import_captions(
        self, query: str, url: str, content: str, *, language: str = "auto"
    ) -> tuple[Tutorial, list[Cue]]:
        """Store a transcript read elsewhere, so learning needs no caption download."""
        tutorial = self.inspect(normalize_query(query), url, language)
        return tutorial, self.cache_imported_captions(tutorial, content)

    def cache_imported_captions(self, tutorial: Tutorial, content: str) -> list[Cue]:
        cues = parse_transcript(content, tutorial.duration)
        key = self.store.key(["captions", tutorial.video_id, tutorial.language])
        payload = [cue.model_dump(mode="json") for cue in cues]
        encoded = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        if len(encoded) > 2 * 1024 * 1024:
            raise ProcessingError("Parsed captions exceed 2 MiB")
        self.store.write("media", key, payload)
        origin_key = self.store.key(["caption-origin", tutorial.video_id, tutorial.language])
        self.store.write("media", origin_key, "browser")
        return cues

    def imported_captions(self, tutorial: Tutorial) -> list[Cue] | None:
        origin_key = self.store.key(["caption-origin", tutorial.video_id, tutorial.language])
        origin = self.store.read("media", origin_key)
        if origin is None:
            return None
        if origin != "browser":
            raise ProcessingError("Unknown imported caption origin")
        key = self.store.key(["captions", tutorial.video_id, tutorial.language])
        payload = self.store.read("media", key)
        if not payload:
            raise ProcessingError("Imported captions are missing from the cache")
        return [Cue.model_validate(item) for item in payload]

    def search(
        self, query: str, *, language: str = "auto", limit: int = 3, refresh: bool = False
    ) -> tuple[list[Tutorial], bool]:
        self.warnings = []
        query = normalize_query(query)
        if not 1 <= limit <= 5:
            raise ProcessingError("Search limit must be between 1 and 5")
        if not re.fullmatch(r"[A-Za-z0-9-]{2,40}", language):
            raise ProcessingError("Use auto or a caption language code")
        key = self.store.key([query.casefold(), language, limit])
        cached = None if refresh else self.store.read("search", key)
        if cached is not None and self.store.fresh(cached, 7 * 86400):
            tutorials = [Tutorial.model_validate(item) for item in cached["tutorials"]]
            return tutorials[: min(limit, CAPTION_TARGET)], True
        raw = json.loads(
            ytdlp(
                [
                    "--flat-playlist",
                    "--dump-single-json",
                    "--skip-download",
                    "--",
                    f"ytsearch8:{query} tutorial",
                ]
            )
        )
        entries = list(
            {
                str(entry["id"]): entry
                for entry in raw["entries"]
                if isinstance(entry, dict)
                and re.fullmatch(r"[A-Za-z0-9_-]{11}", str(entry.get("id", "")))
                and len(terms(query) & terms(str(entry.get("title", ""))))
                / max(1, len(terms(query)))
                >= 0.35
            }.values()
        )

        @candidate_result
        def inspect(entry: dict[str, Any]) -> Tutorial | None:
            data = self._metadata(f"https://www.youtube.com/watch?v={entry['id']}")
            candidate = rank_metadata(query, data, language)
            if candidate:
                self._tracks[(candidate.video_id, candidate.language)] = caption_url(
                    data, candidate
                )
            return candidate

        entries.sort(
            key=lambda entry: len(terms(query) & terms(str(entry.get("title", "")))), reverse=True
        )
        candidates = inspect_candidates(entries[:8], inspect)

        @candidate_result
        def assess(item: Tutorial) -> Tutorial | None:
            cues = self.captions(item, refresh=refresh)
            score, reason = caption_score(cues, item.duration)
            if score < 12 or not any(ACTION_WORDS.search(cue.text) for cue in cues):
                return None
            return item.model_copy(
                update={"score": item.score + score, "reasons": [*item.reasons, reason]}
            )

        candidates.sort(key=lambda item: (-(item.score + preference(query, item)), item.video_id))
        assessed: list[Tutorial] = []
        limited: RateLimitedError | None = None
        for position, candidate in enumerate(candidates):
            enough = min(limit, CAPTION_TARGET)
            if len(assessed) >= enough or (position >= CAPTION_TARGET and assessed):
                break
            try:
                result = assess(candidate)
            except RateLimitedError as error:
                limited = error
                break
            if result is not None and result.score >= 40:
                assessed.append(result)
        if limited is not None and not assessed:
            raise limited
        # 近似相同的质量分数优先选择更短的视频, 避免字幕覆盖率的小数误差决定结果。
        assessed.sort(
            key=lambda item: (
                -round(item.score + preference(query, item), 1),
                item.duration,
                item.video_id,
            )
        )
        # 质量阈值拒绝空洞字幕, 返回结果均已实际读取字幕。
        selected = assessed[:limit]
        if not selected:
            raise ProcessingError(
                "No relevant captioned tutorial met the quality threshold; refine the software, version, and operation"
            )
        if limited is not None:
            self.warnings.append(str(limited))
            return selected, False
        self.store.write(
            "search",
            key,
            {
                "created_at": time.time(),
                "tutorials": [item.model_dump(mode="json") for item in selected],
            },
        )
        return selected, False
