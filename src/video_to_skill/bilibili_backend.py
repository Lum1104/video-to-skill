from __future__ import annotations

import json
import re
import secrets
import shutil
import stat
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, Literal, Self

import httpx
import srt

from video_to_skill.authentication import load_bilibili_cookies
from video_to_skill.bilibili_metadata import (
    BilibiliBackendError,
    BilibiliItem,
    _BilibiliLocator,
    _caption_access,
    _caption_tracks,
    _CaptionStatus,
    _CaptionTrack,
    _collection_page,
    _expected_video,
    _is_int,
    _object,
    _redirect_locator,
    _source_locator,
    _validate_url,
    _video_items,
    caption_language_matches,
)
from video_to_skill.errors import ProcessingError, RateLimitedError
from video_to_skill.utils import atomic_write_text, redact, require_program, run_command

__all__ = [
    "BilibiliArtifact",
    "BilibiliBackend",
    "BilibiliBackendConfig",
    "BilibiliBackendError",
    "BilibiliDownload",
    "BilibiliItem",
    "BilibiliRateLimitedError",
    "DownloadMode",
    "_caption_tracks",
    "_expected_video",
    "_validate_url",
    "caption_language_matches",
    "is_bilibili_rate_limit",
]

DownloadMode = Literal["media", "audio", "subtitle"]
_JSON_LIMIT = 2 * 1024**2


class BilibiliRateLimitedError(BilibiliBackendError, RateLimitedError):
    pass


def is_bilibili_rate_limit(message: str) -> bool:
    pattern = r"(?i)(?:HTTP(?: Error| status|/[\d.]+)?|status(?:[ _]code)?)[\s:'\"=]+(?:412|429)\b"
    return re.search(pattern, message) is not None


def _upstream_error(action: str, error: dict[str, Any]) -> BilibiliBackendError:
    code = error.get("code")
    if code in {412, 429, -412, -429, "http_412", "http_429"} or is_bilibili_rate_limit(
        str(error.get("message", ""))
    ):
        return BilibiliRateLimitedError("Bilibili rate-limited or blocked the request", code=code)
    return BilibiliBackendError(f"Bilibili {action} failed (code={code})", code=code)


@dataclass(frozen=True)
class BilibiliBackendConfig:
    yt_dlp: str = "yt-dlp"
    ffmpeg: str = "ffmpeg"
    cookies_file: Path | None = None
    task_timeout: float = 7200
    max_download_bytes: int = 20 * 1024**3
    max_items: int = 500

    def __post_init__(self) -> None:
        if min(self.task_timeout, self.max_download_bytes, self.max_items) <= 0:
            raise ValueError("Bilibili backend limits must be positive")


@dataclass(frozen=True)
class BilibiliArtifact:
    kind: str
    path: Path
    language: str | None = None
    raw_language: str | None = None
    automatic: bool | None = None
    name: str | None = None


@dataclass(frozen=True)
class BilibiliDownload:
    task_id: str | None
    artifacts: tuple[BilibiliArtifact, ...]
    subtitle_status: _CaptionStatus | Literal["not_requested"] = "not_requested"

    @property
    def media_path(self) -> Path | None:
        return next((item.path for item in self.artifacts if item.kind == "media"), None)

    @property
    def subtitles(self) -> tuple[Path, ...]:
        return tuple(item.path for item in self.artifacts if item.kind == "subtitle")


def _parse_json_object(raw: str | bytes | bytearray, label: str) -> dict[str, Any]:
    try:
        parsed = json.loads(raw)
    except (ValueError, RecursionError):
        raise BilibiliBackendError(f"Invalid Bilibili {label}") from None
    return _object(parsed, label)


def _subtitle_srt(data: dict[str, Any]) -> str:
    body = data.get("body")
    if not isinstance(body, list):
        raise BilibiliBackendError("Bilibili subtitle JSON is missing its body")
    cues: list[srt.Subtitle] = []
    for raw in body:
        cue = _object(raw, "subtitle cue")
        start, end, text = cue.get("from"), cue.get("to"), cue.get("content")
        if not isinstance(text, str):
            raise BilibiliBackendError("Invalid Bilibili subtitle content")
        if not text.strip():
            continue
        if not (
            (_is_int(start) or isinstance(start, float))
            and (_is_int(end) or isinstance(end, float))
            and 0 <= start < end < timedelta.max.total_seconds()
        ):
            raise BilibiliBackendError("Invalid Bilibili subtitle timestamps")
        begin, finish = timedelta(seconds=start), timedelta(seconds=end)
        if begin // timedelta(milliseconds=1) >= finish // timedelta(milliseconds=1):
            raise BilibiliBackendError("Bilibili subtitle timestamps overlap at SRT precision")
        cues.append(srt.Subtitle(len(cues) + 1, begin, finish, text.strip()))
    if not cues:
        raise BilibiliBackendError("Bilibili subtitle contains no speech cues")
    return str(srt.compose(cues))


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Bilibili request timed out")
    return remaining


def _write_subtitle(root: Path, track: _CaptionTrack, data: dict[str, Any]) -> BilibiliArtifact:
    path = root / f"captions.{track.raw_language}.srt"
    atomic_write_text(path, _subtitle_srt(data))
    return BilibiliArtifact(
        kind="subtitle",
        path=path,
        language=track.language,
        raw_language=track.raw_language,
        automatic=track.automatic,
        name=track.name,
    )


def _read_json_response(response: httpx.Response, deadline: float) -> dict[str, Any]:
    if response.status_code != 200:
        raise _upstream_error("request", {"code": f"http_{response.status_code}"})
    length = response.headers.get("Content-Length", "0")
    if not length.isdecimal() or len(length) > 20:
        raise BilibiliBackendError("Invalid Bilibili Content-Length")
    if int(length) > _JSON_LIMIT:
        raise BilibiliBackendError("Bilibili response exceeds the 2 MiB size limit")
    content = bytearray()
    for chunk in response.iter_bytes():
        _remaining(deadline)
        if len(content) + len(chunk) > _JSON_LIMIT:
            raise BilibiliBackendError("Bilibili response exceeds the 2 MiB size limit")
        content.extend(chunk)
    return _parse_json_object(content, "JSON response")


def _media_artifact(root: Path, identity: str, limit: int) -> BilibiliArtifact:
    if root.resolve() != root:
        raise BilibiliBackendError("Bilibili output directory cannot contain symbolic links")
    files = list(root.iterdir())
    if len(files) != 1:
        raise BilibiliBackendError("Bilibili download must produce exactly one media file")
    path = files[0]
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or not info.st_size or path.resolve() != path:
        raise BilibiliBackendError("Bilibili media must be a nonempty regular file")
    extensions = {".mp4", ".m4a", ".mkv", ".webm", ".flv", ".mp3", ".aac", ".flac", ".opus", ".ogg"}
    if path.stem != identity or path.suffix.lower() not in extensions:
        raise BilibiliBackendError("Unexpected Bilibili media filename")
    if info.st_size > limit:
        raise BilibiliBackendError("Bilibili media exceeds the download size limit")
    return BilibiliArtifact("media", path)


def _download_error(output: str) -> BilibiliBackendError:
    if is_bilibili_rate_limit(output):
        return BilibiliRateLimitedError("Bilibili blocked the download (HTTP 412/429)")
    detail = re.sub(r"https?://\S+", "<url>", redact(output)).strip()[-1200:]
    return BilibiliBackendError(f"Bilibili yt-dlp download failed: {detail}")


class BilibiliBackend:
    def __init__(self, config: BilibiliBackendConfig, workdir: Path) -> None:
        self.config = config
        self.workdir = workdir.expanduser().absolute()
        self.download_root = self.workdir / "downloads"
        self._http: httpx.Client | None = None

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def start(self) -> None:
        if self._http is not None:
            raise BilibiliBackendError("Bilibili backend is already started")
        if self.workdir.is_symlink() or self.download_root.is_symlink():
            raise BilibiliBackendError("Bilibili work directories cannot be symbolic links")
        self.download_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.download_root = self.download_root.resolve()
        cookies = httpx.Cookies()
        if self.config.cookies_file:
            try:
                jar = load_bilibili_cookies(self.config.cookies_file, private=True)
            except ProcessingError as error:
                raise BilibiliBackendError(str(error)) from None
            for cookie in jar:
                if cookie.name == "SESSDATA":
                    cookies.jar.set_cookie(cookie)
        self._http = httpx.Client(
            headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.bilibili.com/"},
            cookies=cookies,
            timeout=min(30, self.config.task_timeout),
            follow_redirects=False,
        )

    def close(self) -> None:
        if self._http is not None:
            self._http.close()
            self._http = None

    @contextmanager
    def _stream(self, url: str, deadline: float) -> Iterator[httpx.Response]:
        if self._http is None:
            raise BilibiliBackendError("Bilibili backend is not started")
        try:
            with self._http.stream("GET", url, timeout=min(30, _remaining(deadline))) as response:
                _remaining(deadline)
                yield response
        except httpx.HTTPError as error:
            raise BilibiliBackendError(
                f"Bilibili request failed ({type(error).__name__})"
            ) from None

    def _json(self, url: str, deadline: float) -> dict[str, Any]:
        with self._stream(url, deadline) as response:
            return _read_json_response(response, deadline)

    def _api(self, endpoint: str, params: dict[str, str], deadline: float) -> dict[str, Any]:
        url = httpx.URL(f"https://api.bilibili.com{endpoint}", params=params)
        payload = self._json(str(url), deadline)
        if not _is_int(payload.get("code")):
            raise BilibiliBackendError("Bilibili metadata response is missing its status code")
        if payload["code"] != 0:
            raise _upstream_error("metadata request", payload)
        return _object(payload.get("data"), "metadata response data")

    def _expand_locator(self, locator: _BilibiliLocator, deadline: float) -> _BilibiliLocator:
        for _ in range(3):
            if locator.kind != "short":
                return locator
            with self._stream(locator.url, deadline) as response:
                if not response.has_redirect_location:
                    raise _upstream_error("redirect", {"code": f"http_{response.status_code}"})
                locator = _redirect_locator(locator, response.headers["Location"])
        if locator.kind == "short":
            raise BilibiliBackendError("Bilibili short link exceeds the three-redirect limit")
        return locator

    def _collection(self, locator: _BilibiliLocator, deadline: float) -> tuple[list[str], str]:
        identifiers: list[str] = []
        total: int | None = None
        group = locator.url
        while total is None or len(identifiers) < total:
            number = len(identifiers) // 30 + 1
            if locator.kind == "season":
                endpoint = "/x/polymer/web-space/seasons_archives_list"
                params = {
                    "mid": locator.mid,
                    "season_id": locator.list_id,
                    "sort_reverse": "false",
                    "page_num": str(number),
                    "page_size": "30",
                }
            else:
                endpoint = "/x/series/archives"
                params = {
                    "mid": locator.mid,
                    "series_id": locator.list_id,
                    "only_normal": "true",
                    "pn": str(number),
                    "ps": "30",
                }
            data = self._api(endpoint, params, deadline)
            total, page = _collection_page(locator, data, number, self.config.max_items, total)
            if number == 1 and isinstance(data.get("meta"), dict):
                group = data["meta"].get("name") or group
            identifiers.extend(page)
            if len(set(identifiers)) != len(identifiers):
                raise BilibiliBackendError("Bilibili collection contains duplicate videos")
        return identifiers, group

    def resolve(
        self, url: str, batch: bool = False, episodes: str | None = None
    ) -> list[BilibiliItem]:
        if episodes is not None:
            raise BilibiliBackendError("Bilibili selections require a ?p=N video URL")
        deadline = time.monotonic() + self.config.task_timeout
        locator = self._expand_locator(_source_locator(url), deadline)
        collection = locator.kind in {"season", "series"}
        if collection and not batch:
            raise BilibiliBackendError("Bilibili collection resolution requires batch=True")
        ids, group = self._collection(locator, deadline) if collection else ([locator.avid], None)
        selection = locator.page if batch else locator.page or 1
        items: list[BilibiliItem] = []
        seen: set[str] = set()
        for avid in ids:
            params = {"bvid" if avid.startswith("BV") else "aid": avid}
            data = self._api("/x/web-interface/view", params, deadline)
            remaining = self.config.max_items - len(items)
            for item in _video_items(data, avid, selection, group, remaining):
                if item.cid in seen:
                    raise BilibiliBackendError("Bilibili source contains duplicate part identities")
                seen.add(item.cid)
                items.append(item)
        return items

    def _probe_captions(
        self, item: BilibiliItem, language: str | None, deadline: float
    ) -> tuple[_CaptionStatus, list[_CaptionTrack]]:
        data = self._api("/x/player/wbi/v2", {"bvid": item.avid, "cid": item.cid}, deadline)
        if "cid" in data and str(data["cid"]) != item.cid:
            raise BilibiliBackendError("Bilibili subtitle metadata identifies a different part")
        return _caption_access(
            data, authenticated=self.config.cookies_file is not None, language=language
        )

    def _download_arguments(
        self, item: BilibiliItem, mode: Literal["audio", "media"], root: Path
    ) -> list[str]:
        args = [
            require_program(self.config.yt_dlp),
            "--ignore-config",
            "--no-plugin-dirs",
            "--no-warnings",
            "--no-progress",
            "--no-playlist",
            "--socket-timeout",
            "15",
            "--retries",
            "0",
            "--extractor-retries",
            "0",
            "--fragment-retries",
            "0",
            "--abort-on-unavailable-fragments",
            "--abort-on-error",
            "--max-filesize",
            str(self.config.max_download_bytes),
            "--ffmpeg-location",
            require_program(self.config.ffmpeg),
        ]
        if self.config.cookies_file:
            args += ["--cookies", str(self.config.cookies_file)]
        if mode == "audio":
            args += ["-f", "bestaudio/best"]
        else:
            args += ["-f", "bv*[height<=720]+ba/b[height<=720]/b", "--merge-output-format", "mp4"]
        return [*args, "-o", str(root / f"{item.identity}.%(ext)s"), "--", item.url]

    def download(
        self,
        item: BilibiliItem,
        mode: DownloadMode = "media",
        language: str | None = None,
    ) -> BilibiliDownload:
        if self._http is None:
            raise BilibiliBackendError("Bilibili backend is not started")
        if mode not in {"media", "audio", "subtitle"}:
            raise ValueError(f"Unsupported Bilibili download mode: {mode}")
        locator = _source_locator(item.url)
        if (
            locator.kind != "video"
            or locator.page is None
            or locator.url != item.url
            or locator.avid != item.avid
            or not item.avid.startswith("BV")
        ):
            raise BilibiliBackendError("Bilibili download requires a canonical video part")
        deadline = time.monotonic() + self.config.task_timeout
        if mode == "subtitle":
            if language is not None and not language.strip():
                raise ValueError("Bilibili subtitle language cannot be empty")
            status, tracks = self._probe_captions(item, language, deadline)
            if status != "available":
                return BilibiliDownload(None, (), status)
        root = self.download_root / secrets.token_hex(12)
        root.mkdir(mode=0o700)
        with ExitStack() as cleanup:
            cleanup.callback(shutil.rmtree, root)
            if mode == "subtitle":
                artifacts = tuple(
                    _write_subtitle(root, track, self._json(track.url, deadline))
                    for track in tracks
                )
                download = BilibiliDownload(None, artifacts, "available")
            else:
                result = run_command(
                    self._download_arguments(item, mode, root),
                    check=False,
                    timeout=self.config.task_timeout,
                    provenance_operation="materialize-bilibili-part",
                )
                if result.returncode:
                    raise _download_error(f"{result.stdout}\n{result.stderr}")
                media = _media_artifact(root, item.identity, self.config.max_download_bytes)
                download = BilibiliDownload(None, (media,))
            cleanup.pop_all()
            return download
