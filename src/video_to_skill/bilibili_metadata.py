from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace
from typing import Any, Literal, TypeGuard
from urllib.parse import parse_qs, urljoin, urlsplit

import httpx
from langcodes import Language, tag_is_valid
from pydantic import BaseModel, ConfigDict, Field

from video_to_skill.errors import SourceError
from video_to_skill.url_security import has_sensitive_url_parameters
from video_to_skill.utils import redact

_BVID_RE = re.compile(r"BV[A-Za-z0-9]{10}")
_VIDEO_ID_RE = re.compile(r"BV[A-Za-z0-9]{10}|av[1-9][0-9]*")
_PAGE_RE = re.compile(r"[1-9][0-9]*")


class BilibiliBackendError(SourceError):
    def __init__(self, message: str, *, code: int | str | None = None) -> None:
        super().__init__(redact(message))
        self.code = code


class BilibiliItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    avid: str
    cid: str = Field(pattern=r"^[1-9][0-9]*$")
    url: str
    name: str
    title: str
    cover_url: str
    planned_path: str | None = None
    display_group: str | None = None
    uploader: str = ""
    description: str = ""
    tags: tuple[str, ...] = ()
    pubdate: int = 0
    duration: float = Field(default=0, ge=0, allow_inf_nan=False)

    @property
    def identity(self) -> str:
        return f"bilibili-cid{self.cid}"


def _is_int(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_positive_int(value: object) -> TypeGuard[int]:
    return _is_int(value) and value > 0


def _is_bvid(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and bool(_BVID_RE.fullmatch(value))


def _object(value: object, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise BilibiliBackendError(f"Invalid Bilibili {label}")
    return value


@dataclass(frozen=True)
class _BilibiliLocator:
    kind: Literal["video", "short", "season", "series"]
    url: str
    avid: str = ""
    page: int | None = None
    mid: str = ""
    list_id: str = ""


def _validate_url(url: str) -> None:
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    if (
        parsed.scheme not in {"https", "http"}
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or has_sensitive_url_parameters(url)
        or parsed.port not in {None, 80, 443}
        or not any(
            host == domain or host.endswith(f".{domain}") for domain in ("bilibili.com", "b23.tv")
        )
    ):
        raise BilibiliBackendError("Bilibili backend requires a Bilibili or b23.tv URL")


def _source_locator(url: str) -> _BilibiliLocator:
    if _VIDEO_ID_RE.fullmatch(url):
        url = f"https://www.bilibili.com/video/{url}"
    _validate_url(url)
    parsed = urlsplit(url)
    host = parsed.hostname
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
        "Unsupported Bilibili entry. Use a BV/AV video, b23.tv link, or explicit season/series list"
    )


def _redirect_locator(previous: _BilibiliLocator, location: str) -> _BilibiliLocator:
    locator = _source_locator(urljoin(previous.url, location))
    if previous.page is None:
        return locator
    if locator.page is not None and locator.page != previous.page:
        raise BilibiliBackendError("Bilibili short link has conflicting page selections")
    if locator.kind in {"season", "series"}:
        raise BilibiliBackendError("Bilibili collection short links cannot select a video page")
    if locator.page is None:
        separator = "&" if "?" in locator.url else "?"
        return replace(
            locator, page=previous.page, url=f"{locator.url}{separator}p={previous.page}"
        )
    return locator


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
    if not _is_positive_int(data.get("pubdate")):
        raise BilibiliBackendError("Bilibili metadata is missing publication time")
    identifiers: dict[str, None] = {}
    for number, raw_page in enumerate(pages, start=1):
        page = _object(raw_page, "video page")
        cid, duration = page.get("cid"), page.get("duration")
        if (
            not _is_positive_int(cid)
            or not _is_int(page.get("page"))
            or page["page"] != number
            or str(cid) in identifiers
        ):
            raise BilibiliBackendError("Bilibili video metadata has invalid or unordered pages")
        if not (_is_int(duration) or isinstance(duration, float)) or not 0 < duration < math.inf:
            raise BilibiliBackendError("Bilibili video page has invalid duration")
        identifiers[str(cid)] = None
    return bvid, list(identifiers)


def _video_items(
    data: dict[str, Any], avid: str, selection: int | None, group: str | None, limit: int
) -> list[BilibiliItem]:
    bvid, cids = _expected_video(data, avid)
    if selection is not None and not 1 <= selection <= len(cids):
        raise BilibiliBackendError("Bilibili requested page does not exist")
    pages = range(1, len(cids) + 1) if selection is None else [selection]
    if len(pages) > limit:
        raise BilibiliBackendError("Bilibili source exceeds the item limit")
    title = data.get("title")
    if not isinstance(title, str) or not title.strip():
        raise BilibiliBackendError("Bilibili video metadata is missing its title")
    owner = _object(data.get("owner", {}), "owner")
    return [
        BilibiliItem(
            avid=bvid,
            cid=cids[page - 1],
            url=f"https://www.bilibili.com/video/{bvid}?p={page}",
            title=title,
            name=data["pages"][page - 1].get("part") or title,
            uploader=owner.get("name", ""),
            description=data.get("desc", ""),
            cover_url=data.get("pic", ""),
            duration=data["pages"][page - 1]["duration"],
            pubdate=data["pubdate"],
            display_group=group,
        )
        for page in pages
    ]


_CaptionStatus = Literal["available", "unavailable", "login_required"]


@dataclass(frozen=True)
class _CaptionTrack:
    raw_language: str
    name: str
    automatic: bool
    url: str

    @property
    def language(self) -> str:
        return _caption_language(self.raw_language)


def _caption_language(raw: str) -> str:
    return raw[3:] if raw.casefold().startswith("ai-") else raw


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


def _subtitle_url(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise BilibiliBackendError("Bilibili subtitle track is missing its download URL")
    url = f"https:{value}" if value.startswith("//") else value
    try:
        parsed = httpx.URL(url)
        has_userinfo = urlsplit(url).username is not None
    except (httpx.InvalidURL, ValueError):
        raise BilibiliBackendError("Invalid Bilibili subtitle URL") from None
    if (
        parsed.scheme != "https"
        or has_userinfo
        or parsed.port not in {None, 443}
        or parsed.fragment
        or not re.fullmatch(r"(?:[a-z0-9-]+\.)*(?:hdslb|bilibili)\.com", parsed.host)
    ):
        raise BilibiliBackendError("Invalid Bilibili subtitle URL")
    return str(parsed)


def _caption_tracks(data: dict[str, Any], language: str | None) -> list[_CaptionTrack]:
    subtitle = _object(data.get("subtitle"), "subtitle metadata")
    raw_tracks = subtitle.get("subtitles")
    if not isinstance(raw_tracks, list):
        raise BilibiliBackendError("Bilibili subtitle metadata is missing its track list")
    tracks: list[_CaptionTrack] = []
    for raw_track in raw_tracks:
        track = _object(raw_track, "subtitle track")
        raw, name, ai = track.get("lan"), track.get("lan_doc"), track.get("ai_type")
        if (
            not isinstance(raw, str)
            or not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{1,79}", raw)
            or not isinstance(name, str)
            or not name.strip()
            or not _is_int(ai)
            or ai < 0
        ):
            raise BilibiliBackendError("Bilibili subtitle track lacks language or origin metadata")
        canonical = _caption_language(raw)
        if not canonical or canonical.casefold() in {"danmaku", "live-chat"}:
            raise BilibiliBackendError("Bilibili timed comments cannot be used as speech subtitles")
        if language and not caption_language_matches(raw, canonical, language):
            continue
        url = _subtitle_url(track.get("subtitle_url"))
        tracks.append(_CaptionTrack(raw, name, ai > 0 or canonical != raw, url))
    if len({track.name for track in tracks}) != len(tracks) or len(
        {track.raw_language.casefold() for track in tracks}
    ) != len(tracks):
        raise BilibiliBackendError("Bilibili subtitle tracks have ambiguous language identifiers")
    if raw_tracks and not tracks:
        available = ", ".join(sorted(track["lan"] for track in raw_tracks))
        raise SourceError(
            f"Requested caption language {language!r} is unavailable. "
            f"Available caption languages: {available}"
        )
    return tracks


def _caption_access(
    data: dict[str, Any], *, authenticated: bool, language: str | None
) -> tuple[_CaptionStatus, list[_CaptionTrack]]:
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
                "Bilibili account cannot access subtitles", code="login_required"
            )
        return "login_required", []
    tracks = _caption_tracks(data, language)
    return ("available" if tracks else "unavailable"), tracks
