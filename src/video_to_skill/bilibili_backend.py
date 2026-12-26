from __future__ import annotations

import json
import math
import os
import queue
import re
import secrets
import shutil
import stat
import sys
import threading
import time
import tomllib
from collections import deque
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass, replace
from pathlib import Path
from types import TracebackType
from typing import Any, Literal, Self, TypeGuard
from urllib.parse import parse_qs, urljoin, urlsplit

import httpx
from langcodes import Language, tag_is_valid
from pydantic import BaseModel, ConfigDict, Field
from websockets.sync.client import ClientConnection, connect

from video_to_skill import secure_fs
from video_to_skill.errors import RateLimitedError, SourceError
from video_to_skill.managed_process import ManagedProcess, start_managed_process
from video_to_skill.url_security import has_sensitive_url_parameters
from video_to_skill.utils import redact, require_program

DownloadMode = Literal["media", "audio", "subtitle"]
_TERMINAL_STATES = {"completed", "failed", "cancelled"}
_CAPABILITIES = {
    "download.start",
    "resolve.start",
    "task.get",
    "task.cancel",
    "task.subscribe",
    "task.unsubscribe",
}
_API_ENDPOINTS = {
    "/x/web-interface/view",
    "/x/player/wbi/v2",
    "/x/polymer/web-space/seasons_archives_list",
    "/x/series/archives",
}
_BVID_RE = re.compile(r"BV[A-Za-z0-9]{10}")
_VIDEO_ID_RE = re.compile(r"BV[A-Za-z0-9]{10}|av[1-9][0-9]*")
_PAGE_RE = re.compile(r"[1-9][0-9]*")
_RATE_LIMIT_RE = re.compile(r"(?i)(?:HTTP(?:\s+status)?|status(?:_code)?)[\s:'\"=]+(?:412|429)\b")


def _is_int(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_positive_int(value: object) -> TypeGuard[int]:
    return _is_int(value) and value > 0


def _is_bvid(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and bool(_BVID_RE.fullmatch(value))


def caption_language_matches(raw_language: str, language: str, requested: str) -> bool:
    req_low = requested.strip().casefold()
    if req_low == "auto":
        return True
    candidates = (raw_language.casefold(), language.casefold())
    if any(candidate == req_low or candidate.startswith(f"{req_low}-") for candidate in candidates):
        return True
    if not (tag_is_valid(requested) and tag_is_valid(language)):
        return False
    req = Language.get(requested)
    cand = Language.get(language)
    if not req.language or req.language != cand.language:
        return False
    if cand.script is None and cand.territory is None:
        return True
    req_max = req.maximize()
    cand_max = cand.maximize()
    if req.script and cand_max.script and req.script != cand_max.script:
        return False
    return not (
        req.territory
        and cand_max.territory
        and req.territory != cand_max.territory
        and not (
            req.script is None and cand.territory is None and req_max.script == cand_max.script
        )
    )


class BilibiliBackendError(SourceError):
    def __init__(self, message: str, *, code: int | str | None = None) -> None:
        super().__init__(redact(message))
        self.code = code


class BilibiliRateLimitedError(BilibiliBackendError, RateLimitedError):
    pass


def _upstream_error(action: str, error: dict[str, Any]) -> BilibiliBackendError:
    code = error.get("code")
    message = str(error.get("message", ""))
    if code in {412, 429, -412, -429, "http_412", "http_429"} or _RATE_LIMIT_RE.search(message):
        return BilibiliRateLimitedError(
            "Bilibili rate-limited or blocked the request; queued requests must stop", code=code
        )
    return BilibiliBackendError(f"Bilibili {action} failed (code={code})", code=code)


@dataclass(frozen=True)
class BilibiliBackendConfig:
    command: tuple[str, ...] | None = None
    ffmpeg: str = "ffmpeg"
    auth_file: Path | None = None
    auth_profile: str = "default"
    startup_timeout: float = 20
    task_timeout: float = 7200
    max_download_bytes: int = 20 * 1024**3
    max_items: int = 500

    def __post_init__(self) -> None:
        if self.command is not None and not self.command:
            raise ValueError("Bilibili backend command cannot be empty")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", self.auth_profile):
            raise ValueError("Invalid Bilibili authentication profile")
        if (
            min(self.startup_timeout, self.task_timeout, self.max_download_bytes, self.max_items)
            <= 0
        ):
            raise ValueError("Bilibili backend limits must be positive")


class BilibiliItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    avid: str
    cid: str
    url: str
    name: str
    title: str
    cover_url: str
    planned_path: str
    display_group: str | None = None
    uploader: str = ""
    description: str = ""
    tags: tuple[str, ...] = ()
    pubdate: int = 0
    duration: float = Field(default=0, ge=0)

    @property
    def identity(self) -> str:
        return f"bilibili-cid{self.cid}"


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
    subtitle_status: Literal["available", "unavailable", "login_required", "not_requested"] = (
        "not_requested"
    )

    @property
    def media_path(self) -> Path | None:
        return next((item.path for item in self.artifacts if item.kind == "media"), None)

    @property
    def subtitles(self) -> tuple[Path, ...]:
        return tuple(item.path for item in self.artifacts if item.kind == "subtitle")


@dataclass(frozen=True)
class _CaptionTrack:
    raw_language: str
    name: str
    automatic: bool


@dataclass(frozen=True)
class _BilibiliLocator:
    kind: Literal["video", "short", "season", "series"]
    url: str
    avid: str = ""
    page: int | None = None
    mid: str = ""
    list_id: str = ""


def _source_locator(url: str) -> _BilibiliLocator:
    _validate_url(url)
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    if "?" in parsed.query:
        raise BilibiliBackendError("Bilibili URL contains ambiguous query separators")
    query = parse_qs(parsed.query, keep_blank_values=True)
    if any(len(query[name]) != 1 for name in {"p", "sid", "type"}.intersection(query)):
        raise BilibiliBackendError("Bilibili URL contains duplicate selection parameters")
    page_value = query.get("p", [None])[0]
    if page_value is not None and not _PAGE_RE.fullmatch(page_value):
        raise BilibiliBackendError("Bilibili URL contains an invalid page selection")
    page = int(page_value) if page_value is not None else None
    if host == "b23.tv" and re.fullmatch(r"/[A-Za-z0-9]+/?", parsed.path):
        suffix = f"?{parsed.query}" if parsed.query else ""
        return _BilibiliLocator("short", f"https://b23.tv{parsed.path}{suffix}", page=page)
    if host in {"bilibili.com", "www.bilibili.com", "m.bilibili.com"}:
        matched = re.fullmatch(rf"/video/({_VIDEO_ID_RE.pattern})/?", parsed.path)
        if matched and not {"sid", "type"}.intersection(query):
            video_id = matched.group(1)
            suffix = f"?p={page}" if page is not None else ""
            return _BilibiliLocator(
                "video",
                f"https://www.bilibili.com/video/{video_id}{suffix}",
                avid=video_id.removeprefix("av"),
                page=page,
            )
        matched = re.fullmatch(r"/list/([1-9][0-9]*)/?", parsed.path)
        if matched and "p" not in query and query.get("type", ["series"]) == ["series"]:
            list_id = query.get("sid", [""])[0]
            if _PAGE_RE.fullmatch(list_id):
                mid = matched.group(1)
                return _BilibiliLocator(
                    "series",
                    f"https://space.bilibili.com/{mid}/lists/{list_id}?type=series",
                    mid=mid,
                    list_id=list_id,
                )
    if host == "space.bilibili.com" and "p" not in query:
        matched = re.fullmatch(r"/([1-9][0-9]*)/lists(?:/([1-9][0-9]*))?/?", parsed.path)
        kind = query.get("type", [""])[0]
        if matched and kind in {"season", "series"}:
            mid, path_id = matched.groups()
            list_id = path_id or query.get("sid", [""])[0]
            if _PAGE_RE.fullmatch(list_id) and query.get("sid", [list_id]) == [list_id]:
                return _BilibiliLocator(
                    "season" if kind == "season" else "series",
                    f"https://space.bilibili.com/{mid}/lists/{list_id}?type={kind}",
                    mid=mid,
                    list_id=list_id,
                )
    raise BilibiliBackendError(
        "Unsupported Bilibili entry; use a BV/AV video, b23.tv link, or explicit season/series list"
    )


def _redirect_locator(previous: _BilibiliLocator, location: str) -> _BilibiliLocator:
    locator = _source_locator(urljoin(previous.url, location))
    if previous.page is None:
        return locator
    if locator.page is not None and locator.page != previous.page:
        raise BilibiliBackendError("Bilibili short link has conflicting page selections")
    if locator.kind in {"season", "series"}:
        raise BilibiliBackendError("Bilibili collection short links cannot select a video page")
    url = (
        f"{locator.url.split('?', 1)[0]}?p={previous.page}"
        if locator.kind == "video"
        else locator.url
    )
    return replace(locator, page=previous.page, url=url)


def _collection_page(
    locator: _BilibiliLocator,
    data: dict[str, Any],
    page_number: int,
    limit: int,
    expected_total: int | None,
) -> tuple[int, list[str]]:
    pagination = _object(data.get("page"), "collection pagination")
    total = pagination.get("total")
    if not _is_positive_int(total):
        raise BilibiliBackendError("Bilibili collection has no verifiable positive total")
    if total > limit:
        raise BilibiliBackendError(
            f"Bilibili collection total {total} exceeds the item limit {limit}"
        )
    if expected_total is not None and total != expected_total:
        raise BilibiliBackendError("Bilibili collection changed during pagination")
    number_key, size_key = (
        ("page_num", "page_size") if locator.kind == "season" else ("num", "size")
    )
    if (
        not _is_int(pagination.get(number_key))
        or pagination[number_key] != page_number
        or not _is_int(pagination.get(size_key))
        or pagination[size_key] != 30
    ):
        raise BilibiliBackendError("Bilibili collection returned an unexpected page")
    if locator.kind == "season":
        metadata = _object(data.get("meta"), "collection metadata")
        if (
            str(metadata.get("mid")) != locator.mid
            or str(metadata.get("season_id")) != locator.list_id
            or not _is_int(metadata.get("total"))
            or metadata.get("total") != total
        ):
            raise BilibiliBackendError("Bilibili collection metadata does not match its selection")
    archives = data.get("archives")
    if not isinstance(archives, list) or len(archives) != min(30, total - (page_number - 1) * 30):
        raise BilibiliBackendError("Bilibili collection page is incomplete")
    identifiers: list[str] = []
    for archive in archives:
        identifier = _object(archive, "collection archive").get("bvid")
        if not _is_bvid(identifier):
            raise BilibiliBackendError("Bilibili collection archive has no canonical identifier")
        identifiers.append(identifier)
    return total, identifiers


def _expected_video(data: dict[str, Any], avid: str) -> tuple[str, list[str]]:
    bvid, aid = data.get("bvid"), data.get("aid")
    if not _is_bvid(bvid) or not _is_positive_int(aid) or avid not in {bvid, str(aid)}:
        raise BilibiliBackendError(
            "Bilibili video metadata does not match its requested identifier"
        )
    pages, count = data.get("pages"), data.get("videos")
    if not isinstance(pages, list) or not pages or not _is_int(count) or count != len(pages):
        raise BilibiliBackendError("Bilibili video metadata has an incomplete page list")
    identifiers: list[str] = []
    for number, raw_page in enumerate(pages, start=1):
        page = _object(raw_page, "video page")
        cid = page.get("cid")
        if (
            not _is_positive_int(cid)
            or not _is_int(page.get("page"))
            or page["page"] != number
            or str(cid) in identifiers
        ):
            raise BilibiliBackendError("Bilibili video metadata has invalid or unordered pages")
        identifiers.append(str(cid))
    return bvid, identifiers


def _metadata_items(
    items: list[BilibiliItem], metadata: dict[str, dict[str, Any]]
) -> list[BilibiliItem]:
    enriched: list[BilibiliItem] = []
    for item in items:
        data = metadata[item.avid]
        bvid, aid = data.get("bvid"), data.get("aid")
        if not _is_bvid(bvid) or not _is_positive_int(aid):
            raise BilibiliBackendError("Bilibili metadata is missing canonical video identifiers")
        if item.avid not in {str(aid), bvid}:
            raise BilibiliBackendError(
                "Bilibili metadata does not match the resolved video identifier"
            )
        parsed = urlsplit(item.url)
        video_id = parsed.path.removeprefix("/video/").removesuffix("/")
        if not parsed.path.startswith("/video/") or video_id not in {f"av{aid}", bvid}:
            raise BilibiliBackendError("Bilibili metadata does not match the resolved video URL")
        requested_pages = parse_qs(parsed.query, keep_blank_values=True).get("p", ["1"])
        if len(requested_pages) != 1 or not _PAGE_RE.fullmatch(requested_pages[0]):
            raise BilibiliBackendError("Bilibili resolved video URL has an invalid page selection")
        pages = data.get("pages")
        if not isinstance(pages, list):
            raise BilibiliBackendError("Bilibili metadata is missing pages")
        matches = [
            _object(page, "metadata page")
            for page in pages
            if str(_object(page, "metadata page").get("cid")) == item.cid
        ]
        if len(matches) != 1:
            raise BilibiliBackendError("Bilibili metadata does not identify the resolved cid")
        page = matches[0].get("page")
        if not _is_positive_int(page):
            raise BilibiliBackendError("Bilibili metadata is missing its page number")
        if int(requested_pages[0]) != page:
            raise BilibiliBackendError("Bilibili metadata cid does not match the requested page")
        duration, pubdate = matches[0].get("duration"), data.get("pubdate")
        if (
            not isinstance(duration, (int, float))
            or isinstance(duration, bool)
            or not math.isfinite(duration)
            or duration <= 0
            or not _is_positive_int(pubdate)
        ):
            raise BilibiliBackendError("Bilibili metadata is missing duration or publication time")
        enriched.append(
            item.model_copy(
                update={
                    "avid": bvid,
                    "url": f"https://www.bilibili.com/video/{bvid}?p={page}",
                    "duration": float(duration),
                    "pubdate": pubdate,
                    "tags": tuple(sorted(item.tags)),
                }
            )
        )
    return enriched


def _caption_tracks(data: dict[str, Any], language: str | None) -> list[_CaptionTrack]:
    subtitle = _object(data.get("subtitle"), "subtitle metadata")
    raw_tracks = subtitle.get("subtitles")
    if not isinstance(raw_tracks, list):
        raise BilibiliBackendError("Bilibili subtitle metadata is missing its track list")
    tracks: list[_CaptionTrack] = []
    for raw_track in raw_tracks:
        track = _object(raw_track, "subtitle track")
        raw_language = track.get("lan")
        name = track.get("lan_doc")
        ai_type = track.get("ai_type")
        if (
            not isinstance(raw_language, str)
            or not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{1,79}", raw_language)
            or not isinstance(name, str)
            or not name
            or not _is_int(ai_type)
            or ai_type < 0
        ):
            raise BilibiliBackendError("Bilibili subtitle track lacks language or origin metadata")
        canonical = raw_language.removeprefix("ai-")
        if language is not None and not caption_language_matches(raw_language, canonical, language):
            continue
        subtitle_url = track.get("subtitle_url")
        if not isinstance(subtitle_url, str) or not subtitle_url.strip():
            raise BilibiliBackendError("Bilibili subtitle track is missing its download URL")
        tracks.append(
            _CaptionTrack(
                raw_language=raw_language,
                name=name,
                automatic=ai_type > 0 or raw_language.lower().startswith("ai-"),
            )
        )
    if len({track.name for track in tracks}) != len(tracks) or len(
        {track.raw_language for track in tracks}
    ) != len(tracks):
        raise BilibiliBackendError("Bilibili subtitle tracks have ambiguous language identifiers")
    return tracks


def _caption_artifacts(result: BilibiliDownload, tracks: list[_CaptionTrack]) -> BilibiliDownload:
    if len(result.artifacts) != len(tracks):
        raise BilibiliBackendError(
            "Bilibili subtitle download did not produce every requested track"
        )
    artifacts: list[BilibiliArtifact] = []
    for track in tracks:
        matches = [
            artifact
            for artifact in result.artifacts
            if artifact.path.name.endswith(f".{track.name}.srt")
        ]
        if len(matches) != 1:
            raise BilibiliBackendError(
                "Bilibili subtitle artifact does not match its track metadata"
            )
        artifacts.append(
            replace(
                matches[0],
                raw_language=track.raw_language,
                language=track.raw_language.removeprefix("ai-"),
                automatic=track.automatic,
                name=track.name,
            )
        )
    return replace(result, artifacts=tuple(artifacts), subtitle_status="available")


def _caption_access(
    data: dict[str, Any], *, authenticated: bool, language: str | None
) -> tuple[Literal["available", "unavailable", "login_required"], list[_CaptionTrack]]:
    if authenticated and not _is_positive_int(data.get("login_mid")):
        raise BilibiliBackendError(
            "Bilibili authentication is invalid or expired", code="authentication_failed"
        )
    login_required = data.get("need_login_subtitle")
    if not isinstance(login_required, bool):
        raise BilibiliBackendError("Bilibili subtitle metadata is missing its access status")
    if login_required:
        if authenticated:
            raise BilibiliBackendError(
                "Bilibili authenticated profile cannot access subtitles", code="login_required"
            )
        return "login_required", []
    tracks = _caption_tracks(data, language)
    return ("available" if tracks else "unavailable"), tracks


def _validate_url(url: str) -> None:
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme not in {"https", "http"}
        or parsed.username is not None
        or parsed.password is not None
        or bool(parsed.fragment)
        or has_sensitive_url_parameters(url)
        or parsed.port not in {None, 80, 443}
        or not any(
            host == domain or host.endswith(f".{domain}") for domain in ("bilibili.com", "b23.tv")
        )
    ):
        raise BilibiliBackendError("Bilibili backend requires a Bilibili or b23.tv URL")


@contextmanager
def _directory_descriptor(path: Path) -> Iterator[secure_fs.Directory]:
    with ExitStack() as stack:
        directory = secure_fs.open_directory(path.anchor)
        stack.callback(secure_fs.close_directory, directory)
        for component in path.parts[1:]:
            directory = secure_fs.open_directory(component, dir_fd=directory)
            stack.callback(secure_fs.close_directory, directory)
        yield directory


def _private_file(path: Path, content: str) -> None:
    with _directory_descriptor(path.parent) as directory:
        descriptor = secure_fs.open_file(
            path.name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=directory
        )
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(content)


def _private_directory(path: Path, *, exist_ok: bool = False) -> None:
    with ExitStack() as stack:
        directory = stack.enter_context(_directory_descriptor(path.parent))
        if sys.platform == "win32":
            import ntsecuritycon
            import pywintypes
            import win32file
            import win32security

            descriptor = secure_fs._windows_private_descriptor(0o700)
            acl = win32security.ACL()
            acl.AddAccessAllowedAceEx(
                win32security.ACL_REVISION,
                win32security.OBJECT_INHERIT_ACE | win32security.CONTAINER_INHERIT_ACE,
                ntsecuritycon.FILE_ALL_ACCESS,
                descriptor.GetSecurityDescriptorOwner(),
            )
            descriptor.SetSecurityDescriptorDacl(True, acl, False)
            attributes = pywintypes.SECURITY_ATTRIBUTES()
            attributes.SECURITY_DESCRIPTOR = descriptor
            if not path.exists():
                win32file.CreateDirectory(str(path), attributes)
            elif not exist_ok:
                raise FileExistsError(path)
            child = secure_fs.open_directory(path.name, dir_fd=directory)
            stack.callback(secure_fs.close_directory, child)
            assert isinstance(child, secure_fs.WindowsDirectory)
            secure_fs._verify_windows_permissions(child.handle, descriptor)
        else:
            if exist_ok:
                with suppress(FileExistsError):
                    secure_fs.mkdir(path.name, mode=0o700, dir_fd=directory)
            else:
                secure_fs.mkdir(path.name, mode=0o700, dir_fd=directory)
            child = secure_fs.open_directory(path.name, dir_fd=directory)
            stack.callback(secure_fs.close_directory, child)
            assert isinstance(child, int)
            if stat.S_IMODE(os.fstat(child).st_mode) & 0o077:
                raise BilibiliBackendError("Bilibili directory must be private")


def _object(value: object, label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise BilibiliBackendError(f"Invalid Bilibili backend {label}")
    return value


def _parse_json_object(raw: str | bytes | bytearray, label: str) -> dict[str, Any]:
    try:
        parsed = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as error:
        raise BilibiliBackendError(f"Invalid Bilibili backend {label}") from error
    return _object(parsed, label)


def _failure(result: dict[str, Any]) -> None:
    failures = result.get("failures", [])
    if not isinstance(failures, list):
        raise BilibiliBackendError("Invalid Bilibili backend failures")
    if failures:
        failure = _object(failures[0], "failure")
        raise _upstream_error(f"extraction ({len(failures)} failures)", failure)


def _resolved_items(result: dict[str, Any], max_items: int) -> list[BilibiliItem]:
    _failure(result)
    items = result.get("items")
    if not isinstance(items, list):
        raise BilibiliBackendError("Bilibili resolve result is missing its item list")
    if len(items) > max_items:
        raise BilibiliBackendError(f"Bilibili source exceeds the {max_items} item limit")
    resolved = [BilibiliItem.model_validate(item) for item in items]
    for item in resolved:
        _validate_url(item.url)
        if not re.fullmatch(r"(?:[1-9][0-9]*|BV[A-Za-z0-9]+)", item.avid) or not _PAGE_RE.fullmatch(
            item.cid
        ):
            raise BilibiliBackendError("Invalid Bilibili resolved item identity")
    identities = [item.identity for item in resolved]
    if len(identities) != len(set(identities)):
        raise BilibiliBackendError("Bilibili source contains duplicate item identities")
    return resolved


def _artifact_path(raw: object, root: Path) -> Path:
    if not isinstance(raw, str) or not raw:
        raise BilibiliBackendError("Bilibili artifact is missing its path")
    if root.resolve() != root:
        raise BilibiliBackendError("Bilibili download directory cannot contain symbolic links")
    path = Path(raw)
    if not path.is_absolute() or not path.is_relative_to(root):
        raise BilibiliBackendError("Bilibili artifact is outside the download directory")
    relative = path.relative_to(root)
    if ".." in relative.parts:
        raise BilibiliBackendError("Bilibili artifact contains a parent path")
    if path.resolve() != path:
        raise BilibiliBackendError("Bilibili artifact cannot contain symbolic links")
    current = root
    for component in relative.parts:
        current /= component
        if current.is_symlink():
            raise BilibiliBackendError("Bilibili artifact cannot contain symbolic links")
    metadata = path.stat()
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_size == 0:
        raise BilibiliBackendError("Bilibili artifact must be a nonempty regular file")
    return path


def _download_result(
    task_id: str,
    result: dict[str, Any],
    root: Path,
    mode: DownloadMode,
    max_bytes: int,
) -> BilibiliDownload:
    _failure(result)
    items = result.get("items")
    if not isinstance(items, list) or len(items) != 1:
        raise BilibiliBackendError("Bilibili atomic download must produce exactly one item")
    item = _object(items[0], "download item")
    if item.get("state") not in {"done", "skipped"}:
        raise BilibiliBackendError("Bilibili download item did not finish")
    raw_artifacts = item.get("artifacts")
    if not isinstance(raw_artifacts, list):
        raise BilibiliBackendError("Bilibili download result is missing artifacts")
    artifacts: list[BilibiliArtifact] = []
    total_bytes = 0
    paths: set[Path] = set()
    for raw_artifact in raw_artifacts:
        artifact = _object(raw_artifact, "artifact")
        kind = artifact.get("kind")
        if kind not in ({"subtitle"} if mode == "subtitle" else {"media"}):
            raise BilibiliBackendError("Bilibili download returned an unrequested artifact kind")
        path = _artifact_path(artifact.get("path"), root)
        if path in paths:
            raise BilibiliBackendError("Bilibili download returned duplicate artifacts")
        paths.add(path)
        total_bytes += path.stat().st_size
        if total_bytes > max_bytes:
            raise BilibiliBackendError("Bilibili artifacts exceed the download size limit")
        if kind == "subtitle" and (path.suffix != ".srt" or "." not in path.stem):
            raise BilibiliBackendError("Bilibili subtitle artifact has no language identifier")
        artifacts.append(BilibiliArtifact(kind=kind, path=path))
    if mode != "subtitle" and len(artifacts) != 1:
        raise BilibiliBackendError("Bilibili download did not produce one media artifact")
    return BilibiliDownload(task_id=task_id, artifacts=tuple(artifacts))


def _load_auth_cookies(auth_file: Path, auth_profile: str) -> httpx.Cookies:
    cookies = httpx.Cookies()
    with _directory_descriptor(auth_file.parent) as directory:
        descriptor = secure_fs.open_file(auth_file.name, os.O_RDONLY, dir_fd=directory)
        with os.fdopen(descriptor, "rb") as handle:
            metadata = os.fstat(handle.fileno())
            if not stat.S_ISREG(metadata.st_mode) or (
                os.name != "nt" and stat.S_IMODE(metadata.st_mode) & 0o077
            ):
                raise BilibiliBackendError("Bilibili auth file must be a private regular TOML file")
            if metadata.st_size > 1024**2:
                raise BilibiliBackendError("Bilibili auth file exceeds the size limit")
            auth_data = tomllib.load(handle)
    profiles = _object(auth_data.get("profiles"), "auth profiles")
    profile = _object(profiles.get(auth_profile), "auth profile")
    sessdata = profile.get("sessdata", profile.get("SESSDATA"))
    if not isinstance(sessdata, str) or not sessdata:
        raise BilibiliBackendError("Bilibili auth profile has no SESSDATA")
    cookies.set("SESSDATA", sessdata, domain=".bilibili.com", path="/")
    return cookies


class BilibiliBackend:
    def __init__(self, config: BilibiliBackendConfig, workdir: Path) -> None:
        self.config = config
        self.workdir = Path(workdir).expanduser().absolute()
        self.download_root = self.workdir / "downloads"
        self._session: Path | None = None
        self._process: ManagedProcess | None = None
        self._connection: ClientConnection | None = None
        self._reader: threading.Thread | None = None
        self._ready: queue.Queue[str | None] = queue.Queue()
        self._events: deque[dict[str, Any]] = deque()
        self._active_tasks: set[str] = set()
        self._request_id = 0
        self._http: httpx.Client | None = None
        self.info: dict[str, Any] = {}

    def __enter__(self) -> Self:
        try:
            self.start()
        except BaseException as error:
            self._close_preserving_error(error)
            raise
        return self

    def __exit__(
        self,
        exception_type: type[BaseException] | None,
        exception: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if exception is not None:
            self._close_preserving_error(exception)
        else:
            self.close()

    def _close_preserving_error(self, error: BaseException) -> None:
        try:
            self.close()
        except BaseException as cleanup_error:
            raise error from cleanup_error

    def start(self) -> None:
        if self._process is not None:
            raise BilibiliBackendError("Bilibili backend is already started")
        command = self.config.command
        if command is None:
            from video_to_skill.bilibili_runtime import yutto_command

            command = yutto_command()
        executable = require_program(command[0])
        ffmpeg = require_program(self.config.ffmpeg)
        if self.workdir.is_symlink():
            raise BilibiliBackendError("Bilibili work directory cannot be a symbolic link")
        self.workdir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.workdir = self.workdir.resolve()
        self.download_root = self.workdir / "downloads"
        if self.download_root.is_symlink():
            raise BilibiliBackendError("Bilibili download root cannot be a symbolic link")
        _private_directory(self.download_root, exist_ok=True)
        self._session = self.workdir / f".yutto-session-{secrets.token_hex(12)}"
        _private_directory(self._session)
        temporary_root = self._session / "temporary"
        _private_directory(temporary_root)
        token = secrets.token_urlsafe(48)
        token_file = self._session / "token"
        config_file = self._session / "yutto.toml"
        _private_file(token_file, token)
        _private_file(
            config_file,
            "[basic]\nfetch_workers = 2\nnum_workers = 2\njobs = 1\n"
            "no_color = true\nno_progress = true\n",
        )
        if self.config.auth_file is None:
            auth_file = self._session / "auth.toml"
            _private_file(auth_file, "[profiles]\n")
            cookies = httpx.Cookies()
        else:
            auth_file = self.config.auth_file.expanduser().absolute()
            cookies = _load_auth_cookies(auth_file, self.config.auth_profile)
        self._http = httpx.Client(
            headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.bilibili.com/"},
            cookies=cookies,
            timeout=min(30, self.config.task_timeout),
            follow_redirects=False,
        )
        arguments = [
            executable,
            *command[1:],
            "serve",
            "--config",
            str(config_file),
            "--host",
            "127.0.0.1",
            "--port",
            "0",
            "--token-file",
            str(token_file),
            "--auth-file",
            str(auth_file),
            "--download-root",
            str(self.download_root),
            "--tmp-root",
            str(temporary_root),
            "--ffmpeg-path",
            ffmpeg,
            "--max-fetch-workers",
            "2",
            "--max-download-workers",
            "2",
            "--task-limit",
            str(max(256, self.config.max_items * 3 + 2)),
            "--jobs",
            "1",
        ]
        environment = {
            **os.environ,
            "PYTHONUNBUFFERED": "1",
            "TMPDIR": str(temporary_root),
            "TMP": str(temporary_root),
            "TEMP": str(temporary_root),
        }
        environment.pop("YUTTO_SERVER_TOKEN", None)
        self._process = start_managed_process(
            arguments,
            cwd=self._session,
            environment=environment,
        )
        self._reader = threading.Thread(target=self._read_startup, daemon=True)
        self._reader.start()
        try:
            endpoint = self._ready.get(timeout=self.config.startup_timeout)
        except queue.Empty as error:
            raise BilibiliBackendError("Bilibili backend startup timed out") from error
        if endpoint is None:
            raise BilibiliBackendError("Bilibili backend exited before opening its local service")
        self._connection = connect(
            endpoint,
            proxy=None,
            open_timeout=self.config.startup_timeout,
            close_timeout=3,
            compression=None,
            max_size=16 * 1024**2,
        )
        deadline = time.monotonic() + self.config.startup_timeout
        authenticated = self._rpc("server.authenticate", {"token": token}, deadline)
        if authenticated.get("authenticated") is not True:
            raise BilibiliBackendError("Bilibili backend authentication failed")
        self.info = self._rpc("server.info", {}, deadline)
        if (
            self.info.get("name") != "yutto"
            or self.info.get("protocol_version") != 1
            or not isinstance(self.info.get("capabilities"), list)
            or not _CAPABILITIES.issubset(self.info["capabilities"])
        ):
            raise BilibiliBackendError("Bilibili backend lacks required JSON-RPC v1 capabilities")

    def _read_startup(self) -> None:
        assert self._process is not None and self._process.stdout is not None
        announced = False
        try:
            for line in self._process.stdout:
                match = re.search(r"ws://127\.0\.0\.1:([0-9]{1,5})(?![0-9])", line)
                if match and not announced:
                    port = int(match.group(1))
                    if 1 <= port <= 65535:
                        self._ready.put(f"ws://127.0.0.1:{port}")
                        announced = True
        finally:
            if not announced:
                self._ready.put(None)

    def _receive(self, deadline: float) -> dict[str, Any]:
        if self._connection is None:
            raise BilibiliBackendError("Bilibili backend is not connected")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Bilibili backend task timed out")
        message = self._connection.recv(timeout=remaining)
        if not isinstance(message, str):
            raise BilibiliBackendError("Bilibili backend sent a non-text message")
        payload = _parse_json_object(message, "RPC message")
        if payload.get("jsonrpc") != "2.0":
            raise BilibiliBackendError("Bilibili backend sent an invalid RPC version")
        return payload

    def _rpc(self, method: str, params: dict[str, Any], deadline: float) -> dict[str, Any]:
        if self._connection is None:
            raise BilibiliBackendError("Bilibili backend is not connected")
        if time.monotonic() >= deadline:
            raise TimeoutError("Bilibili backend task timed out")
        self._request_id += 1
        request_id = self._request_id
        self._connection.send(
            json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        )
        while True:
            message = self._receive(deadline)
            if message.get("method") == "task.event" and "id" not in message:
                self._events.append(_object(message.get("params"), "task event"))
                continue
            if message.get("id") != request_id:
                raise BilibiliBackendError("Bilibili backend sent an unexpected RPC response")
            if "error" in message:
                raise _upstream_error(method, _object(message["error"], "RPC error"))
            return _object(message.get("result"), "RPC result")

    def _request(
        self, url: str, *, batch: bool, episodes: str | None, mode: DownloadMode
    ) -> dict[str, Any]:
        _validate_url(url)
        return {
            "source": {"url": url},
            "access": {
                "auth_profile": self.config.auth_profile,
                "login_strict": self.config.auth_file is not None,
            },
            "scope": {"batch": batch},
            "selection": {"episodes": episodes if episodes is not None else "1~-1"},
            "resources": {
                "video": mode == "media",
                "audio": mode in {"media", "audio"},
                "subtitle": mode == "subtitle",
                "subtitle_languages": None,
                "danmaku": False,
                "metadata": False,
                "cover": False,
                "chapter_info": False,
                "save_cover": False,
            },
            "stream": {"video_quality": 64, "audio_quality": 30280},
            "output": {
                "directory": ".",
                "temporary_directory": ".",
                "format": "mp4",
                "audio_only_format": "m4a",
            },
            "network": {"fetch_workers": 2, "download_workers": 2},
        }

    def _run_task(
        self, kind: str, request: dict[str, Any], deadline: float | None = None
    ) -> tuple[str, dict[str, Any]]:
        try:
            return self._wait_task(
                kind,
                request,
                deadline if deadline is not None else time.monotonic() + self.config.task_timeout,
            )
        except BaseException as error:
            self._close_preserving_error(error)
            raise

    def _wait_task(
        self, kind: str, request: dict[str, Any], deadline: float
    ) -> tuple[str, dict[str, Any]]:
        snapshot = self._rpc(f"{kind}.start", {"request": request}, deadline)
        task_id = snapshot.get("task_id")
        if not isinstance(task_id, str) or not task_id:
            raise BilibiliBackendError("Bilibili backend returned an invalid task identifier")
        self._active_tasks.add(task_id)
        replay = self._rpc("task.subscribe", {"task_id": task_id, "after_seq": 0}, deadline)
        events = replay.get("events")
        if not isinstance(events, list):
            raise BilibiliBackendError("Bilibili backend returned an invalid event replay")
        self._events.extend(_object(event, "replayed event") for event in events)
        snapshot = self._rpc("task.get", {"task_id": task_id}, deadline)
        last_seq = 0
        listed_count = 0
        while snapshot.get("state") not in _TERMINAL_STATES:
            if self._events:
                event = self._events.popleft()
            else:
                message = self._receive(deadline)
                if message.get("method") != "task.event" or "id" in message:
                    raise BilibiliBackendError("Bilibili backend sent an unexpected task message")
                event = _object(message.get("params"), "task event")
            if event.get("task_id") != task_id:
                continue
            sequence = event.get("seq")
            if not _is_int(sequence):
                raise BilibiliBackendError("Bilibili backend returned an invalid event sequence")
            if sequence <= last_seq:
                continue
            last_seq = sequence
            if event.get("kind") == "item_listed":
                listed_count += 1
                if listed_count > self.config.max_items:
                    raise BilibiliBackendError("Bilibili source exceeds the item limit")
            if event.get("kind") == "progress":
                progress = _object(event.get("data"), "progress")
                if progress.get("unit") == "bytes":
                    size = max(progress.get("current") or 0, progress.get("total") or 0)
                    if size > self.config.max_download_bytes:
                        raise BilibiliBackendError("Bilibili download exceeds the size limit")
            if event.get("state") in _TERMINAL_STATES:
                snapshot = self._rpc("task.get", {"task_id": task_id}, deadline)
        self._active_tasks.remove(task_id)
        if snapshot.get("kind") != kind:
            raise BilibiliBackendError("Bilibili backend returned the wrong task kind")
        if snapshot.get("state") != "completed":
            raise _upstream_error(
                f"{kind} task {snapshot.get('state')}",
                _object(snapshot.get("error") or {}, "task error"),
            )
        self._rpc("task.unsubscribe", {"task_id": task_id}, deadline)
        return task_id, _object(snapshot.get("result"), "task result")

    def resolve(
        self, url: str, batch: bool = False, episodes: str | None = None
    ) -> list[BilibiliItem]:
        return self._resolve(url, batch, episodes, time.monotonic() + self.config.task_timeout)

    def _resolve(
        self, url: str, batch: bool, episodes: str | None, deadline: float
    ) -> list[BilibiliItem]:
        if episodes is not None:
            raise BilibiliBackendError("Bilibili selections require a ?p=N video URL")
        locator = self._expand_locator(_source_locator(url), deadline)
        if locator.kind in {"season", "series"} and not batch:
            raise BilibiliBackendError("Bilibili collection resolution requires batch=True")
        identifiers = (
            self._collection_identifiers(locator, deadline)
            if locator.kind in {"season", "series"}
            else [locator.avid]
        )
        metadata: dict[str, dict[str, Any]] = {}
        expected: list[tuple[str, str]] = []
        selected_batch = batch and locator.page is None
        for avid in identifiers:
            data = self._api("/x/web-interface/view", self._id_params(avid), deadline)
            bvid, pages = _expected_video(data, avid)
            metadata[bvid] = metadata[str(data["aid"])] = {
                key: data.get(key) for key in ("bvid", "aid", "pages", "pubdate")
            }
            if locator.kind == "video" and not selected_batch:
                page = locator.page or 1
                if page > len(pages):
                    raise BilibiliBackendError("Bilibili requested page does not exist")
                pages = [pages[page - 1]]
            expected.extend((bvid, cid) for cid in pages)
            if len(expected) > self.config.max_items:
                raise BilibiliBackendError("Bilibili source exceeds the item limit")
        request = self._request(locator.url, batch=selected_batch, episodes=None, mode="subtitle")
        _, result = self._run_task("resolve", request, deadline)
        items = _resolved_items(result, self.config.max_items)
        if any(item.avid not in metadata for item in items):
            raise BilibiliBackendError("Bilibili resolve returned a video outside its selection")
        enriched = _metadata_items(items, metadata)
        if [(item.avid, item.cid) for item in enriched] != expected:
            raise BilibiliBackendError("Bilibili resolved list is incomplete or out of order")
        return enriched

    def _expand_locator(self, locator: _BilibiliLocator, deadline: float) -> _BilibiliLocator:
        if self._http is None:
            raise BilibiliBackendError("Bilibili backend is not started")
        for _ in range(3):
            if locator.kind != "short":
                return locator
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Bilibili short-link resolution timed out")
            with self._http.stream("GET", locator.url, timeout=min(30, remaining)) as response:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Bilibili short-link resolution timed out")
                if response.status_code not in {301, 302, 303, 307, 308}:
                    raise _upstream_error(
                        "short-link redirect", {"code": f"http_{response.status_code}"}
                    )
                location = response.headers.get("Location")
                if not location:
                    raise BilibiliBackendError("Bilibili short link has no redirect destination")
                locator = _redirect_locator(locator, location)
        if locator.kind == "short":
            raise BilibiliBackendError("Bilibili short link exceeds the three-redirect limit")
        return locator

    def _collection_identifiers(self, locator: _BilibiliLocator, deadline: float) -> list[str]:
        identifiers: list[str] = []
        total: int | None = None
        page_number = 1
        while total is None or len(identifiers) < total:
            if locator.kind == "season":
                endpoint = "/x/polymer/web-space/seasons_archives_list"
                params = {
                    "mid": locator.mid,
                    "season_id": locator.list_id,
                    "sort_reverse": "false",
                    "page_num": str(page_number),
                    "page_size": "30",
                }
            else:
                endpoint = "/x/series/archives"
                params = {
                    "mid": locator.mid,
                    "series_id": locator.list_id,
                    "only_normal": "true",
                    "pn": str(page_number),
                    "ps": "30",
                }
            data = self._api(endpoint, params, deadline)
            total, page = _collection_page(locator, data, page_number, self.config.max_items, total)
            identifiers.extend(page)
            if len(set(identifiers)) != len(identifiers):
                raise BilibiliBackendError(
                    "Bilibili collection contains duplicate video identifiers"
                )
            page_number += 1
        if len(identifiers) != total:
            raise BilibiliBackendError("Bilibili collection is incomplete")
        return identifiers

    @staticmethod
    def _id_params(avid: str) -> dict[str, str]:
        return {"bvid" if avid.startswith("BV") else "aid": avid}

    def _api(
        self, endpoint: str, params: dict[str, str], deadline: float | None = None
    ) -> dict[str, Any]:
        if endpoint not in _API_ENDPOINTS:
            raise ValueError("Unsupported Bilibili metadata endpoint")
        if self._http is None:
            raise BilibiliBackendError("Bilibili backend is not started")
        now = time.monotonic()
        deadline = min(
            deadline if deadline is not None else now + self.config.task_timeout, now + 30
        )
        if deadline <= now:
            raise TimeoutError("Bilibili metadata request timed out")
        with self._http.stream(
            "GET", f"https://api.bilibili.com{endpoint}", params=params, timeout=deadline - now
        ) as response:
            if response.status_code != 200:
                raise _upstream_error("metadata request", {"code": f"http_{response.status_code}"})
            raw_length = response.headers.get("Content-Length")
            if raw_length is not None:
                try:
                    declared_bytes = int(raw_length)
                except ValueError as error:
                    raise BilibiliBackendError(
                        "Bilibili metadata returned an invalid Content-Length"
                    ) from error
                if declared_bytes > 2 * 1024**2:
                    raise BilibiliBackendError("Bilibili metadata exceeds the 2 MiB size limit")
            content = bytearray()
            for chunk in response.iter_bytes():
                if time.monotonic() > deadline:
                    raise TimeoutError("Bilibili metadata request timed out")
                content.extend(chunk)
                if len(content) > 2 * 1024**2:
                    raise BilibiliBackendError("Bilibili metadata exceeds the 2 MiB size limit")
        payload = _parse_json_object(content, "metadata response")
        code = payload.get("code")
        if not _is_int(code):
            raise BilibiliBackendError("Bilibili metadata response is missing its status code")
        if code != 0:
            raise _upstream_error("metadata request", {"code": code})
        return _object(payload.get("data"), "metadata response data")

    def _probe_captions(
        self, item: BilibiliItem, language: str | None, deadline: float | None = None
    ) -> tuple[Literal["available", "unavailable", "login_required"], list[_CaptionTrack]]:
        data = self._api(
            "/x/player/wbi/v2", {**self._id_params(item.avid), "cid": item.cid}, deadline
        )
        return _caption_access(
            data, authenticated=self.config.auth_file is not None, language=language
        )

    def download(
        self,
        item: BilibiliItem | str,
        mode: DownloadMode = "media",
        language: str | None = None,
    ) -> BilibiliDownload:
        deadline = time.monotonic() + self.config.task_timeout
        if mode not in {"media", "audio", "subtitle"}:
            raise ValueError(f"Unsupported Bilibili download mode: {mode}")
        if language is not None:
            language = language.strip()
            if not language:
                raise ValueError("Bilibili subtitle language cannot be empty")
        if isinstance(item, str):
            resolved = self._resolve(item, False, None, deadline)
            if len(resolved) != 1:
                raise BilibiliBackendError("Bilibili download needs one resolved item")
            item = resolved[0]
        if _source_locator(item.url).kind != "video":
            raise BilibiliBackendError("Bilibili download requires an atomic video URL")
        tracks: list[_CaptionTrack] = []
        if mode == "subtitle":
            status, tracks = self._probe_captions(item, language, deadline)
            if status != "available":
                return BilibiliDownload(task_id=None, artifacts=(), subtitle_status=status)
        request = self._request(item.url, batch=False, episodes=None, mode=mode)
        directory = secrets.token_hex(12)
        request["output"]["directory"] = directory
        request["output"]["temporary_directory"] = directory
        if language is not None:
            request["resources"]["subtitle_languages"] = [language]
        complete = False
        output_root = self.download_root / directory
        try:
            task_id, result = self._run_task("download", request, deadline)
            downloaded = _download_result(
                task_id,
                result,
                output_root,
                mode,
                self.config.max_download_bytes,
            )
            verified = _caption_artifacts(downloaded, tracks) if mode == "subtitle" else downloaded
            complete = True
            return verified
        finally:
            if not complete and output_root.exists():
                shutil.rmtree(output_root)

    def close(self) -> None:
        with ExitStack() as cleanup:
            cleanup.callback(self._events.clear)
            cleanup.callback(self._active_tasks.clear)
            cleanup.callback(self._cleanup_session)
            cleanup.callback(self._close_http)
            cleanup.callback(self._stop_process)
            self._close_connection()

    def _close_connection(self) -> None:
        if self._connection is None:
            return
        try:
            for task_id in tuple(self._active_tasks):
                self._rpc("task.cancel", {"task_id": task_id}, time.monotonic() + 3)
                self._active_tasks.remove(task_id)
        finally:
            self._connection.close()
            self._connection = None

    def _close_http(self) -> None:
        if self._http is not None:
            self._http.close()
            self._http = None

    def _cleanup_session(self) -> None:
        if self._session is not None:
            if self._session.exists():
                shutil.rmtree(self._session)
            self._session = None

    def _stop_process(self) -> None:
        process = self._process
        if process is None:
            return
        try:
            process.stop_tree()
        finally:
            if self._reader is not None:
                self._reader.join(timeout=5)
            if process.stdout is not None:
                process.stdout.close()
            self._process = None
