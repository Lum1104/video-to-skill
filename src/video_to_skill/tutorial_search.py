from __future__ import annotations

import io
import json
import logging
import re
import sys
import tempfile
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from datetime import date, datetime
from functools import lru_cache, wraps
from pathlib import Path
from threading import Event
from typing import Any, Literal, ParamSpec, TypeVar
from urllib.parse import urlsplit

import httpx
import jieba
import webvtt
from platformdirs import user_cache_path

from video_to_skill.authentication import browser_cookie_session
from video_to_skill.bilibili_backend import (
    BilibiliBackendError,
    caption_language_matches,
    is_bilibili_rate_limit,
)
from video_to_skill.config import Settings, load_settings
from video_to_skill.errors import (
    DependencyError,
    ProcessingError,
    RateLimitedError,
    SourceError,
    VideoToSkillError,
)
from video_to_skill.fast_models import (
    Cue,
    Tutorial,
    TutorialChapter,
    bilibili_url,
    clean_text,
    normalize_query,
    tutorial_platform,
    tutorial_url,
    youtube_url,
)
from video_to_skill.fast_store import FastStore
from video_to_skill.models import MaterializedSource, SourceDescriptor
from video_to_skill.sources import BilibiliSourceAdapter
from video_to_skill.transcript import (
    Transcriber,
    best_caption,
    caption_quality,
    explicit_asr_enabled,
    load_transcriber,
    prepare_asr_language,
    transcribe,
)
from video_to_skill.utils import javascript_runtime, run_command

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
BILIBILI_RATE_LIMIT_MESSAGE = (
    "Bilibili stopped this connection (HTTP 412/429). Pending requests were stopped; "
    "try again later or import authorized timed captions with import-captions."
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
    *,
    stop_on_failure: bool = False,
) -> list[Tutorial]:
    stopped = Event()

    def inspect_unless_stopped(entry: dict[str, Any]) -> Tutorial | None:
        if stopped.is_set():
            return None
        return inspect(entry)

    def stop_on_rate_limit(future: Future[Tutorial | None]) -> None:
        error = future.exception()
        if error is not None and (stop_on_failure or isinstance(error, RateLimitedError)):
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
    runtime = javascript_runtime()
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


def bilibili_search_arguments(query: str) -> list[str]:
    query = normalize_query(query)
    return [
        sys.executable,
        "-m",
        "yt_dlp",
        "--ignore-config",
        "--no-plugin-dirs",
        "--no-warnings",
        "--no-progress",
        "--socket-timeout",
        "15",
        "--retries",
        "0",
        "--extractor-retries",
        "0",
        "--abort-on-error",
        "--flat-playlist",
        "--dump-single-json",
        "--skip-download",
        "--",
        f"bilisearch8:{query}",
    ]


def bilibili_search_metadata(query: str) -> dict[str, Any]:
    result = run_command(
        bilibili_search_arguments(query),
        timeout=60,
        check=False,
    )
    if result.returncode:
        if is_bilibili_rate_limit(f"{result.stdout}\n{result.stderr}"):
            raise RateLimitedError(BILIBILI_RATE_LIMIT_MESSAGE)
        raise ProcessingError("Bilibili search failed; check network access and update yt-dlp")
    data: dict[str, Any] = json.loads(result.stdout)
    return data


def fast_settings(config: Path | None = None, asr_provider: str | None = None) -> Settings:
    settings = load_settings(config, asr_provider=asr_provider)
    if "asr_provider" not in settings.model_fields_set:
        settings = settings.model_copy(update={"asr_provider": "none"})
    return settings


_CJK_RE = re.compile(r"[\u3400-\u9fff]+")
_WORD_RE = re.compile(r"[\w.]+")
_STOPWORDS = frozenset(
    {
        "how",
        "to",
        "the",
        "a",
        "in",
        "tutorial",
        "如何",
        "怎么",
        "教程",
        "教学",
    }
)


@lru_cache(maxsize=1)
def chinese_tokenizer() -> Any:
    directory = user_cache_path("video-to-skill") / "tokenizer"
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        directory = Path(tempfile.gettempdir()) / "video-to-skill-tokenizer"
        directory.mkdir(parents=True, exist_ok=True)
    jieba.setLogLevel(logging.WARNING)
    tokenizer = jieba.Tokenizer()
    tokenizer.tmp_dir = str(directory)
    tokenizer.initialize()
    return tokenizer


def terms(value: str) -> set[str]:
    tokens: set[str] = set()
    for phrase in _CJK_RE.findall(value):
        pieces = [
            token
            for token in chinese_tokenizer().cut_for_search(phrase)
            if token.strip() and token not in _STOPWORDS
        ]
        multi = [token for token in pieces if len(token) > 1]
        tokens.update(multi or pieces)
    tokens.update(_WORD_RE.findall(_CJK_RE.sub(" ", value).casefold()))
    return tokens - _STOPWORDS


def _score_tutorial(
    query: str,
    *,
    title: str,
    duration: float,
    chapters: list[TutorialChapter],
    uploaded: date | None,
    shown_platforms: list[str],
    base_bonus: float = 0.0,
    caption_reason: str | None = None,
) -> tuple[float, list[str]] | None:
    if not 20 <= duration <= 7200:
        return None
    versions, title_versions = version_evidence(query, title)
    if versions and title_versions and not versions <= title_versions:
        return None
    query_terms = terms(query)
    relevance = len(query_terms & terms(title)) / max(1, len(query_terms))
    if relevance < 0.35:
        return None
    reasons = [f"Title matches {relevance:.0%} of query terms"]
    if caption_reason is not None:
        reasons.append(caption_reason)
    score = relevance * 40 + base_bonus
    if chapters:
        score += 10
        reasons.append(f"{len(chapters)} timestamped chapters")
    if 60 <= duration <= 1200:
        score += 10
        reasons.append("Duration between 1 and 20 minutes")
    if versions and versions <= title_versions:
        score += 10
        reasons.append("Requested version appears in the title")
    if uploaded is None:
        reasons.append("Upload date unknown")
    elif (date.today() - uploaded).days > 730:
        reasons.append(f"Warning: older than 2 years (uploaded {uploaded.isoformat()})")
    else:
        reasons.append(f"Uploaded {uploaded.isoformat()}")
    wanted = platforms(query)
    if wanted and not shown_platforms:
        reasons.append("Operating system not stated")
    elif wanted and not set(wanted) & set(shown_platforms):
        reasons.append(
            f"Warning: made for {' and '.join(shown_platforms)}, not {' and '.join(wanted)}"
        )
    return score, reasons


def rank_bilibili_source(query: str, source: SourceDescriptor, language: str) -> Tutorial | None:
    duration = source.duration
    if duration is None:
        return None
    chapters = [
        TutorialChapter(title=chapter.title, start=chapter.start, end=chapter.end or duration)
        for chapter in source.chapters[:200]
        if 0 <= chapter.start < (chapter.end or duration) <= duration
    ]
    uploaded = upload_date(source.metadata.get("upload_date"))
    shown = platforms(source.title) or platforms(source.description or "")
    scored = _score_tutorial(
        query,
        title=source.title,
        duration=duration,
        chapters=chapters,
        uploaded=uploaded,
        shown_platforms=shown,
    )
    if scored is None:
        return None
    score, reasons = scored
    avid = str(source.metadata["avid"])
    return Tutorial(
        video_id=avid if avid.startswith("BV") else f"av{avid}",
        source_platform="bilibili",
        avid=avid,
        cid=int(source.metadata["cid"]),
        page=int(source.metadata["page"]),
        title=source.title,
        creator=source.creator or "Unknown",
        duration=duration,
        language=language,
        automatic=False,
        chapters=chapters,
        score=score,
        reasons=reasons,
        uploaded=uploaded.isoformat() if uploaded else None,
        platforms=shown,
    )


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
    uploaded = upload_date(data.get("upload_date"))
    shown = (
        platforms(title)
        or platforms(" ".join(map(str, data.get("tags") or [])))
        or platforms(str(data.get("description") or "")[:500])
    )
    scored = _score_tutorial(
        query,
        title=title,
        duration=duration,
        chapters=chapters,
        uploaded=uploaded,
        shown_platforms=shown,
        base_bonus=5 if automatic else 20,
        caption_reason="Automatic captions" if automatic else "Creator-provided captions",
    )
    if scored is None:
        return None
    score, reasons = scored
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
    clean_text(content)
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

    return [
        Cue(
            id=f"cue-{index + 1}",
            start=start,
            end=spoken[index + 1][0] if index + 1 < len(spoken) else duration,
            text=" ".join(text.split()),
        )
        for index, (start, text) in enumerate(spoken)
    ]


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
    def __init__(self, store: FastStore, settings: Settings | None = None):
        self.store = store
        selected = settings if settings is not None else fast_settings()
        self.settings = selected.model_copy(update={"cache_root": store.root})
        self._tracks: dict[tuple[str, str], str] = {}
        self.warnings: list[str] = []

    def resolve_language(self, language: str | None = None) -> str:
        return self.settings.language if language is None else language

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

    def inspect(self, query: str, url: str, language: str | None = None) -> Tutorial:
        language = self.resolve_language(language)
        url = tutorial_url(url)
        if tutorial_platform(url) == "bilibili":
            sources = BilibiliSourceAdapter().inspect(url, self.settings, batch=False)
            if len(sources) != 1:
                raise ProcessingError(
                    "Select one Bilibili episode with a video URL and p parameter"
                )
            source = sources[0]
            candidate = rank_bilibili_source(query, source, language)
            if candidate is None:
                raise ProcessingError("Video lacks query relevance or a suitable duration")
            self.store.write(
                "media",
                self.store.key(["source", candidate.cache_identity]),
                source.model_dump(mode="json"),
            )
            return candidate
        data = self._metadata(url)
        candidate = rank_metadata(query, data, language)
        if candidate is None:
            raise ProcessingError(
                "Video lacks matching timed captions, query relevance, or a suitable duration"
            )
        self._tracks[(candidate.video_id, candidate.language)] = caption_url(data, candidate)
        return candidate

    def materialize(
        self,
        tutorial: Tutorial,
        *,
        need_media: bool,
        refresh: bool = False,
        for_transcription: bool = False,
    ) -> MaterializedSource:
        if tutorial.source_platform != "bilibili":
            raise ProcessingError("This materialization path requires a Bilibili tutorial")
        source_key = self.store.key(["source", tutorial.cache_identity])
        cached = None if refresh else self.store.read("media", source_key)
        if cached is None:
            sources = BilibiliSourceAdapter().inspect(tutorial.url, self.settings, batch=False)
            source = next(
                (item for item in sources if int(item.metadata["cid"]) == tutorial.cid), None
            )
            if source is None:
                raise ProcessingError("Bilibili inspection did not return the selected episode")
            self.store.write("media", source_key, source.model_dump(mode="json"))
        else:
            source = SourceDescriptor.model_validate(cached)
        media_mode: Literal["audio", "media"] = "audio" if for_transcription else "media"
        materialized_key = self.store.key(
            ["materialized", tutorial.cache_identity, media_mode]
            if need_media
            else ["materialized", tutorial.cache_identity, "captions", tutorial.language]
        )
        destination = self.store.path(
            "media", self.store.key(["assets", tutorial.cache_identity]), ""
        )
        retained = None if refresh else self.store.read("media", materialized_key)
        if retained is not None:
            materialized = MaterializedSource.model_validate(retained)
            if (
                materialized.directory != destination
                or int(materialized.source.metadata["cid"]) != tutorial.cid
            ):
                raise ProcessingError("Cached Bilibili materialization does not match its episode")
            for path in materialized.caption_paths:
                self.store.validate_artifact(path, max_bytes=2 * 1024 * 1024)
            for media_path in (materialized.media_path, materialized.audio_path):
                if media_path is not None:
                    self.store.validate_artifact(
                        media_path, max_bytes=self.settings.max_download_bytes
                    )
            if not need_media or materialized.media_path is not None:
                return materialized
        self.store.workspace.ensure_directory(destination)
        settings = self.settings.model_copy(update={"language": tutorial.language})
        if need_media:
            materialized = BilibiliSourceAdapter().materialize_media(
                source, destination, settings, mode=media_mode
            )
        else:
            materialized = BilibiliSourceAdapter().materialize(
                source, destination, settings, need_media=False
            )
        self.store.write("media", source_key, materialized.source.model_dump(mode="json"))
        self.store.write("media", materialized_key, materialized.model_dump(mode="json"))
        return materialized

    def _bilibili_captions(self, tutorial: Tutorial, *, refresh: bool = False) -> list[Cue]:
        selection_key = self.store.key(
            ["caption-selection", tutorial.cache_identity, tutorial.language]
        )
        selection = None if refresh else self.store.read("media", selection_key)
        if selection is not None:
            tutorial.language = selection["language"]
            tutorial.automatic = selection["automatic"]
            tutorial.caption_origin = selection["origin"]
            imported = self.imported_captions(tutorial)
            if imported is not None:
                return imported
        key = self.store.key(["captions", tutorial.cache_identity, tutorial.language])
        cached = None if refresh else self.store.read("media", key)
        if cached is not None:
            return [Cue.model_validate(item) for item in cached]
        materialized = self.materialize(tutorial, need_media=False, refresh=refresh)
        segments, _, _ = best_caption(materialized, tutorial.language)
        quality, _ = caption_quality(segments, tutorial.duration)
        transcriber: Transcriber | None = None
        language_settings = self.settings.model_copy(update={"language": tutorial.language})
        if quality < 0.25 and explicit_asr_enabled(self.settings):
            transcriber = load_transcriber(self.settings.asr_provider)
            prepare_asr_language(materialized.source, language_settings, transcriber)
            audio = self.materialize(tutorial, need_media=True, for_transcription=True)
            materialized = audio.model_copy(
                update={
                    "source": materialized.source,
                    "caption_paths": materialized.caption_paths,
                }
            )
        segments, warnings = transcribe(materialized, language_settings, transcriber=transcriber)
        if not segments:
            raise ProcessingError("Bilibili returned no timed transcript evidence")
        self.warnings.extend(warnings)
        tutorial.language = segments[0].language or "und"
        imported = self.imported_captions(tutorial)
        if imported is not None:
            return imported
        tutorial.automatic = segments[0].origin.value in {"auto-caption", "asr"}
        tutorial.caption_origin = segments[0].origin.value
        cues = [
            Cue(id=f"cue-{index + 1}", start=item.start, end=item.end, text=item.text)
            for index, item in enumerate(segments)
        ]
        self.store.write(
            "media",
            self.store.key(["captions", tutorial.cache_identity, tutorial.language]),
            [cue.model_dump(mode="json") for cue in cues],
        )
        selection = {
            "language": tutorial.language,
            "automatic": tutorial.automatic,
            "origin": tutorial.caption_origin,
        }
        self.store.write("media", selection_key, selection)
        resolved_selection_key = self.store.key(
            ["caption-selection", tutorial.cache_identity, tutorial.language]
        )
        if resolved_selection_key != selection_key:
            self.store.write("media", resolved_selection_key, selection)
        return cues

    def captions(self, tutorial: Tutorial, *, refresh: bool = False) -> list[Cue]:
        imported = self.imported_captions(tutorial)
        if imported is not None:
            return imported
        if tutorial.source_platform == "bilibili":
            return self._bilibili_captions(tutorial, refresh=refresh)
        key = self.store.key(["captions", tutorial.cache_identity, tutorial.language])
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
        self, query: str, url: str, content: str, *, language: str | None = None
    ) -> tuple[Tutorial, list[Cue]]:
        """Store a transcript read elsewhere, so learning needs no caption download."""
        tutorial = self.inspect(normalize_query(query), url, self.resolve_language(language))
        return tutorial, self.cache_imported_captions(tutorial, content)

    def cache_imported_captions(self, tutorial: Tutorial, content: str) -> list[Cue]:
        cues = parse_transcript(content, tutorial.duration)
        key = self.store.key(["captions", tutorial.cache_identity, tutorial.language])
        payload = [cue.model_dump(mode="json") for cue in cues]
        encoded = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        if len(encoded) > 2 * 1024 * 1024:
            raise ProcessingError("Parsed captions exceed 2 MiB")
        self.store.write("media", key, payload)
        origin_key = self.store.key(["caption-origin", tutorial.cache_identity, tutorial.language])
        self.store.write("media", origin_key, "browser")
        if tutorial.source_platform == "bilibili":
            index_key = self.store.key(["caption-imports", tutorial.cache_identity])
            languages = self.store.read("media", index_key) or []
            self.store.write(
                "media",
                index_key,
                [tutorial.language, *[item for item in languages if item != tutorial.language]],
            )
            tutorial.caption_origin = "imported-caption"
            tutorial.automatic = False
        return cues

    def imported_captions(self, tutorial: Tutorial) -> list[Cue] | None:
        language = tutorial.language
        if tutorial.source_platform == "bilibili":
            languages = (
                self.store.read(
                    "media", self.store.key(["caption-imports", tutorial.cache_identity])
                )
                or []
            )
            if language not in languages:
                matched = next(
                    (
                        candidate
                        for candidate in languages
                        if caption_language_matches(candidate, candidate, language)
                    ),
                    None,
                )
                if matched is not None:
                    language = matched
                elif "auto" in languages:
                    language = "auto"
                elif language == "auto" and languages:
                    language = languages[0]
        origin_key = self.store.key(["caption-origin", tutorial.cache_identity, language])
        origin = self.store.read("media", origin_key)
        if origin is None:
            return None
        if origin != "browser":
            raise ProcessingError("Unknown imported caption origin")
        key = self.store.key(["captions", tutorial.cache_identity, language])
        payload = self.store.read("media", key)
        if not payload:
            raise ProcessingError("Imported captions are missing from the cache")
        if tutorial.source_platform == "bilibili":
            tutorial.language = language
            tutorial.caption_origin = "imported-caption"
            tutorial.automatic = False
        return [Cue.model_validate(item) for item in payload]

    def search(
        self,
        query: str,
        *,
        language: str | None = None,
        limit: int = 3,
        refresh: bool = False,
        source_platform: str = "youtube",
    ) -> tuple[list[Tutorial], bool]:
        self.warnings = []
        language = self.resolve_language(language)
        query = normalize_query(query)
        if not 1 <= limit <= 5:
            raise ProcessingError("Search limit must be between 1 and 5")
        if not re.fullmatch(r"[A-Za-z0-9-]{2,40}", language):
            raise ProcessingError("Use auto or a caption language code")
        if source_platform not in {"youtube", "bilibili"}:
            raise ProcessingError("Source platform must be youtube or bilibili")
        if source_platform == "bilibili":
            return self._search_bilibili(query, language=language, limit=limit, refresh=refresh)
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

    def _search_bilibili(
        self, query: str, *, language: str, limit: int, refresh: bool
    ) -> tuple[list[Tutorial], bool]:
        key = self.store.key(["bilibili", query.casefold(), language, limit])
        cached = None if refresh else self.store.read("search", key)
        if cached is not None and self.store.fresh(cached, 7 * 86400):
            return [Tutorial.model_validate(item) for item in cached["tutorials"]][
                : min(limit, CAPTION_TARGET)
            ], True
        raw = bilibili_search_metadata(query)
        raw_entries = raw.get("entries")
        if not isinstance(raw_entries, list):
            raise ProcessingError("Bilibili search returned no candidate list")
        entries: dict[str, dict[str, Any]] = {}
        query_terms = terms(query)
        for entry in raw_entries:
            if not isinstance(entry, dict):
                continue
            target = entry.get("url") or entry.get("webpage_url") or entry.get("id")
            if not target:
                continue
            try:
                url = bilibili_url(str(target))
            except (ProcessingError, ValueError):
                continue
            title = str(entry.get("title") or "")
            entries[url] = {"url": url, "title": title}
        ordered_entries = sorted(
            entries.values(),
            key=lambda item: len(query_terms & terms(item["title"])),
            reverse=True,
        )

        with browser_cookie_session(self.settings, ["https://www.bilibili.com/"]) as authenticated:
            previous_settings = self.settings
            self.settings = authenticated
            try:

                def inspect(entry: dict[str, Any]) -> Tutorial | None:
                    try:
                        sources = BilibiliSourceAdapter().inspect(
                            entry["url"], authenticated, batch=False
                        )
                    except (RateLimitedError, BilibiliBackendError, DependencyError):
                        raise
                    except (SourceError, ValueError):
                        return None
                    if len(sources) != 1:
                        return None
                    candidate = rank_bilibili_source(query, sources[0], language)
                    if candidate is not None:
                        self.store.write(
                            "media",
                            self.store.key(["source", candidate.cache_identity]),
                            sources[0].model_dump(mode="json"),
                        )
                    return candidate

                candidates = inspect_candidates(ordered_entries[:8], inspect, stop_on_failure=True)
                candidates.sort(
                    key=lambda item: (-(item.score + preference(query, item)), item.video_id)
                )
                assessed: list[Tutorial] = []
                identities: set[int] = set()
                last_caption_error: VideoToSkillError | None = None
                for candidate in candidates:
                    if len(identities) >= CAPTION_TARGET:
                        break
                    if candidate.cid is None or candidate.cid in identities:
                        continue
                    identities.add(candidate.cid)
                    try:
                        cues = self.captions(candidate, refresh=refresh)
                    except (RateLimitedError, BilibiliBackendError, DependencyError):
                        raise
                    except VideoToSkillError as error:
                        if "requires login" in str(error).casefold():
                            raise
                        last_caption_error = error
                        continue
                    score, reason = caption_score(cues, candidate.duration)
                    if score >= 12 and any(ACTION_WORDS.search(cue.text) for cue in cues):
                        origin_score = 5 if candidate.automatic else 20
                        candidate.score += score + origin_score
                        candidate.reasons.extend([str(candidate.caption_origin), reason])
                        if candidate.score >= 40:
                            assessed.append(candidate)
                    if len(assessed) >= min(limit, CAPTION_TARGET):
                        break
            finally:
                self.settings = previous_settings
        assessed.sort(
            key=lambda item: (
                -round(item.score + preference(query, item), 1),
                item.duration,
                item.video_id,
            )
        )
        if not assessed:
            if last_caption_error is not None:
                raise last_caption_error
            raise ProcessingError(
                "No relevant Bilibili tutorial met the timed-evidence quality threshold"
            )
        self.store.write(
            "search",
            key,
            {
                "created_at": time.time(),
                "tutorials": [item.model_dump(mode="json") for item in assessed],
            },
        )
        return assessed, False
