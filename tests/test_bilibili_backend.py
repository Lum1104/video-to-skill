import os
import time
from pathlib import Path

import httpx
import pytest
import srt
from yt_dlp import parse_options

from video_to_skill.bilibili_backend import (
    BilibiliBackend,
    BilibiliBackendConfig,
    BilibiliBackendError,
    BilibiliItem,
    BilibiliRateLimitedError,
    _caption_access,
    _caption_tracks,
    _collection_page,
    _download_error,
    _expected_video,
    _media_artifact,
    _parse_json_object,
    _read_json_response,
    _redirect_locator,
    _source_locator,
    _subtitle_srt,
    _upstream_error,
    _validate_url,
    _write_subtitle,
    caption_language_matches,
)
from video_to_skill.bilibili_metadata import _video_items
from video_to_skill.errors import DependencyError, RateLimitedError, SourceError
from video_to_skill.utils import require_program

_VIDEO = "https://www.bilibili.com/video/BV1vL411G7N7"
_COURSE = "https://www.bilibili.com/video/BV1qW411b7tz"
_COLLECTION = "https://space.bilibili.com/2235963/lists/95081?type=season"
_COLLECTION_BVIDS = [
    "BV1aT4y127cv",
    "BV1hP4y1n7WL",
    "BV15L4y1b7m8",
    "BV1BP4y1E7Dj",
    "BV1ES4y1j7NB",
    "BV1oY411t7s1",
    "BV1qL4y1W7BM",
    "BV1PZ4y1f7Sw",
    "BV1Pu41197Mo",
    "BV1i34y1y72Z",
    "BV1cb4y147iU",
    "BV1Dv4y1P7hN",
    "BV1je4y1E7Rp",
    "BV1Z24y177cK",
    "BV16VBGYTEsq",
    "BV1pctq6LEhb",
]
_VIEW = {
    "bvid": "BV1vL411G7N7",
    "aid": 463665680,
    "videos": 1,
    "pubdate": 1634554558,
    "title": "如何为你的B站视频添加进度条",
    "pages": [{"cid": 427178148, "page": 1, "duration": 670}],
}
_TRACK = {
    "lan": "ai-zh",
    "lan_doc": "中文自动字幕",
    "ai_type": 1,
    "subtitle_url": "//aisubtitle.hdslb.com/bfs/subtitle.json",
}


def _item() -> BilibiliItem:
    return _video_items(_VIEW, "463665680", 1, None, 1)[0]


def test_backend_lifecycle_and_deadline(tmp_path: Path) -> None:
    with BilibiliBackend(BilibiliBackendConfig(), tmp_path) as backend:
        client = backend._http
        assert client is not None
        assert client.headers["Referer"] == "https://www.bilibili.com/"
        assert client.headers["User-Agent"] == "Mozilla/5.0"
        assert not client.follow_redirects
        with pytest.raises(BilibiliBackendError, match="already started"):
            backend.start()
        with pytest.raises(TimeoutError):
            backend._api("/x/web-interface/view", {"aid": "463665680"}, time.monotonic() - 1)
        with pytest.raises(BilibiliBackendError, match="batch=True"):
            backend.resolve(_COLLECTION)
        with pytest.raises(BilibiliBackendError, match="selection"):
            backend.resolve(_VIDEO, episodes="1~3")
    assert client.is_closed
    with pytest.raises(BilibiliBackendError, match="not started"):
        backend.download(_item())


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "https://bilibili.com.attacker.example/video/av1234",
        "https://attacker.example/?site=bilibili.com",
        "https://token@www.bilibili.com/video/av1234",
        "https://www.bilibili.com:444/video/av1234",
        "https://www.bilibili.com/video/av1234#fragment",
        "https://www.bilibili.com/video/av1234?token=private-value",
        "https://www.bilibili.com/video/av1234?SESSDATA=private-value",
        "https://www.bilibili.com/video/av1234?bili_jct=private-value",
    ],
)
def test_backend_rejects_non_bilibili_sources(url: str) -> None:
    with pytest.raises(BilibiliBackendError):
        _validate_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://space.bilibili.com/3546619314178489/lists?sid=3221717?type=season",
        "https://space.bilibili.com/3546619314178489",
        "https://space.bilibili.com/3546619314178489/lists/3221717",
        "https://www.bilibili.com/bangumi/play/ep1",
        "https://www.bilibili.com/cheese/play/ep1",
        f"{_VIDEO}?p=1&p=2",
        f"{_VIDEO}?p=0",
        f"{_VIDEO}?p=",
        f"{_VIDEO}?p=-1",
        f"{_COLLECTION}&sid=3221717",
        f"{_COLLECTION}&p=2",
        "https://www.bilibili.com.attacker.invalid/video/BV1vL411G7N7",
        "https://api.bilibili.com/video/BV1vL411G7N7",
    ],
)
def test_source_locator_rejects_ambiguous_or_unsupported_entries(url: str) -> None:
    with pytest.raises(BilibiliBackendError):
        _source_locator(url)


def test_short_link_preserves_page_selection_and_rejects_conflicts() -> None:
    original = _source_locator("https://b23.tv/BV1qW411b7tz?p=2")
    intermediate = _redirect_locator(original, "https://b23.tv/BV1qW411b7tz")
    assert intermediate.url == original.url
    selected = _redirect_locator(intermediate, f"{_COURSE}/")
    assert selected.page == 2
    assert selected.url == f"{_COURSE}?p=2"
    with pytest.raises(BilibiliBackendError, match="conflicting"):
        _redirect_locator(original, f"{_COURSE}?p=1")
    with pytest.raises(BilibiliBackendError, match="cannot select"):
        _redirect_locator(original, _COLLECTION)
    with pytest.raises(BilibiliBackendError):
        _redirect_locator(original, "https://example.invalid/video/BV1qW411b7tz?p=2")


def test_source_locator_normalizes_explicit_season_and_series_entries() -> None:
    canonical = _source_locator(_COLLECTION)
    alias = _source_locator("https://space.bilibili.com/2235963/lists?sid=95081&type=season")
    assert canonical == alias
    assert canonical.kind == "season"
    assert canonical.mid == "2235963"
    assert canonical.list_id == "95081"
    series = _source_locator("https://www.bilibili.com/list/2235963?sid=95081")
    assert series.kind == "series"
    assert series.url == "https://space.bilibili.com/2235963/lists/95081?type=series"


@pytest.mark.parametrize("kind", ["series", "season"])
def test_collection_pagination_and_limits(kind: str) -> None:
    locator = _source_locator(f"https://space.bilibili.com/2235963/lists/95081?type={kind}")
    number, size = ("page_num", "page_size") if kind == "season" else ("num", "size")
    data = {
        "page": {number: 2, size: 30, "total": 46},
        "meta": {"mid": 2235963, "season_id": 95081, "total": 46},
        "archives": [{"bvid": bvid} for bvid in _COLLECTION_BVIDS],
    }
    assert _collection_page(locator, data, 2, 46, 46) == (46, _COLLECTION_BVIDS)
    with pytest.raises(BilibiliBackendError, match="total 46 exceeds the item limit 45"):
        _collection_page(locator, data, 2, 45, 46)
    with pytest.raises(BilibiliBackendError, match="unexpected page"):
        _collection_page(locator, data, 1, 46, 46)
    with pytest.raises(BilibiliBackendError, match="incomplete"):
        _collection_page(locator, {**data, "archives": []}, 2, 46, 46)
    with pytest.raises(BilibiliBackendError, match="changed during pagination"):
        _collection_page(locator, data, 2, 46, 45)
    if kind == "season":
        with pytest.raises(BilibiliBackendError, match="does not match"):
            _collection_page(locator, {**data, "meta": {}}, 2, 46, 46)


def test_view_metadata_normalizes_bv_and_av_aliases() -> None:
    item = _item()
    assert _source_locator("av463665680").avid == "463665680"
    assert _source_locator("BV1vL411G7N7").url == _VIDEO
    assert item == _video_items(_VIEW, "BV1vL411G7N7", None, None, 1)[0]
    assert item.avid == "BV1vL411G7N7"
    assert item.identity == "bilibili-cid427178148"
    assert item.url == f"{_VIDEO}?p=1"
    assert item.name == item.title == _VIEW["title"]
    assert item.duration == 670
    assert item.pubdate == 1634554558


def test_view_metadata_selects_parts_and_preserves_collection_order() -> None:
    data = {
        **_VIEW,
        "videos": 2,
        "owner": {"name": "作者"},
        "pic": "https://i0.hdslb.com/example.jpg",
        "desc": "教程说明",
        "pages": [
            {"cid": 123, "page": 1, "duration": 120, "part": "入门"},
            {"cid": 456, "page": 2, "duration": 180, "part": "练习"},
        ],
    }
    items = _video_items(data, "463665680", None, "教程", 2)
    assert [item.identity for item in items] == ["bilibili-cid123", "bilibili-cid456"]
    assert [item.url for item in items] == [f"{_VIDEO}?p=1", f"{_VIDEO}?p=2"]
    assert _video_items(data, "BV1vL411G7N7", 2, "教程", 1) == [items[1]]
    assert items[1].name == "练习"
    assert items[1].display_group == "教程"
    assert items[1].uploader == "作者"
    assert items[1].description == data["desc"]
    assert items[1].cover_url == data["pic"]
    with pytest.raises(BilibiliBackendError, match="item limit"):
        _video_items(data, "463665680", None, None, 1)
    with pytest.raises(BilibiliBackendError, match="does not exist"):
        _video_items(data, "463665680", 3, None, 2)


@pytest.mark.parametrize(
    "changes",
    [
        {"aid": 1},
        {"bvid": "invalid"},
        {"pubdate": 0},
        {"videos": 2},
        {"videos": True},
        {"pages": [{"cid": 0, "page": 1, "duration": 20}]},
        {"pages": [{"cid": 42, "page": 2, "duration": 20}]},
        {"pages": [{"cid": 42, "page": 1, "duration": 0}]},
        {"pages": [{"cid": 42, "page": 1, "duration": float("inf")}]},
        {"pages": [{"cid": 42, "page": 1, "duration": True}]},
        {"videos": 2, "pages": [{"cid": 42, "page": i, "duration": 20} for i in (1, 2)]},
    ],
)
def test_view_rejects_invalid_metadata(changes: dict[str, object]) -> None:
    with pytest.raises(BilibiliBackendError):
        _expected_video({**_VIEW, **changes}, "463665680")


def test_caption_language_matches_bcp47_tags_and_rejects_conflicting_regions() -> None:
    assert caption_language_matches("ai-zh", "zh", "zh-CN")
    assert caption_language_matches("ai-zh", "zh", "zh-Hans")
    assert caption_language_matches("zh-CN", "zh-CN", "zh")
    assert not caption_language_matches("zh-CN", "zh-CN", "zh-TW")
    assert not caption_language_matches("en", "en", "zh-CN")


def test_caption_access_distinguishes_login_gate_from_empty_tracks() -> None:
    data = {"need_login_subtitle": True, "login_mid": 0, "subtitle": {"subtitles": []}}
    assert _caption_access(data, authenticated=False, language=None) == ("login_required", [])
    with pytest.raises(BilibiliBackendError) as failure:
        _caption_access(data, authenticated=True, language=None)
    assert failure.value.code == "authentication_failed"
    with pytest.raises(BilibiliBackendError) as blocked:
        _caption_access({**data, "login_mid": 42}, authenticated=True, language=None)
    assert blocked.value.code == "login_required"
    data["need_login_subtitle"] = False
    assert _caption_access(data, authenticated=False, language=None) == ("unavailable", [])
    with pytest.raises(BilibiliBackendError, match="access status"):
        _caption_access({"subtitle": {"subtitles": []}}, authenticated=False, language=None)


@pytest.mark.parametrize("login_mid", [None, 0, -1, "0", "123", False, True])
def test_caption_access_rejects_invalid_authenticated_identity(login_mid: object) -> None:
    data = {"need_login_subtitle": False, "login_mid": login_mid, "subtitle": {"subtitles": []}}
    with pytest.raises(BilibiliBackendError) as failure:
        _caption_access(data, authenticated=True, language=None)
    assert failure.value.code == "authentication_failed"


def test_caption_metadata_preserves_language_and_origin() -> None:
    manual = {
        "lan": "en",
        "lan_doc": "English",
        "ai_type": 0,
        "subtitle_url": "https://subtitle.bilibili.com:443/manual.json",
    }
    data = {"need_login_subtitle": False, "subtitle": {"subtitles": [_TRACK, manual]}}
    status, tracks = _caption_access(data, authenticated=False, language="zh-Hans")
    assert status == "available"
    assert len(tracks) == 1
    track = tracks[0]
    assert track.automatic and track.raw_language == "ai-zh" and track.language == "zh"
    assert track.name == _TRACK["lan_doc"]
    assert track.url == f"https:{_TRACK['subtitle_url']}"
    manual_track = _caption_tracks(data, "en")[0]
    assert not manual_track.automatic
    assert manual_track.name == "English"
    assert _caption_tracks(data, "auto") == [track, manual_track]
    with pytest.raises(SourceError, match="Available caption languages: ai-zh, en"):
        _caption_tracks(data, "fr")


@pytest.mark.parametrize(
    "url",
    [
        "http://hdslb.com/track.json",
        "file:///track.json",
        "//notbilibili.com/track.json",
        "https://hdslb.com.attacker.invalid/track.json",
        "https://127.0.0.1/track.json",
        "https://user:password@hdslb.com/track.json",
        "https://@hdslb.com/track.json",
        "https://bilibili.com:9443/track.json",
        "https://b23.tv/track.json",
        "https://bilibili.com:invalid/track.json",
    ],
)
def test_subtitle_url_is_checked_before_download(url: str) -> None:
    with pytest.raises(BilibiliBackendError, match="subtitle URL"):
        _caption_tracks({"subtitle": {"subtitles": [{**_TRACK, "subtitle_url": url}]}}, None)


@pytest.mark.parametrize(
    "tracks",
    [
        [_TRACK, _TRACK],
        [{**_TRACK, "lan": "danmaku"}],
        [{**_TRACK, "lan": "ai-live-chat"}],
        [{**_TRACK, "lan": "../zh"}],
        [{**_TRACK, "ai_type": None}],
        [{**_TRACK, "subtitle_url": ""}],
    ],
)
def test_caption_track_requires_unambiguous_speech_metadata(tracks: list[dict]) -> None:
    with pytest.raises(BilibiliBackendError):
        _caption_tracks({"subtitle": {"subtitles": tracks}}, None)


def test_subtitle_json_round_trips_through_srt(tmp_path: Path) -> None:
    response = httpx.Response(
        200,
        json={
            "body": [
                {"from": 0, "to": 1.25, "content": " 打开设置 "},
                {"from": 1.25, "to": 1.5, "content": " "},
                {"from": 1.5, "to": 3.05, "content": "选择显示选项"},
            ]
        },
    )
    data = _read_json_response(response, time.monotonic() + 10)
    track = _caption_tracks({"subtitle": {"subtitles": [_TRACK]}}, "zh-CN")[0]
    artifact = _write_subtitle(tmp_path, track, data)
    assert artifact.kind == "subtitle"
    assert artifact.path == tmp_path / "captions.ai-zh.srt"
    assert artifact.raw_language == "ai-zh" and artifact.language == "zh"
    assert artifact.name == _TRACK["lan_doc"] and artifact.automatic
    assert list(tmp_path.iterdir()) == [artifact.path]
    cues = list(srt.parse(artifact.path.read_text(encoding="utf-8")))
    assert [(cue.index, cue.content) for cue in cues] == [(1, "打开设置"), (2, "选择显示选项")]
    assert [(c.start.total_seconds(), c.end.total_seconds()) for c in cues] == [
        (0, 1.25),
        (1.5, 3.05),
    ]


def test_bounded_json_checks_declared_size_and_streamed_bytes() -> None:
    deadline = time.monotonic() + 10
    limit = 2 * 1024**2
    body = b" " * (limit - 2) + b"{}"
    assert _read_json_response(httpx.Response(200, content=body), deadline) == {}
    with pytest.raises(BilibiliBackendError, match="2 MiB"):
        _read_json_response(httpx.Response(200, content=body + b" "), deadline)
    with pytest.raises(BilibiliBackendError, match="2 MiB"):
        _read_json_response(httpx.Response(200, content=iter([body, b" "])), deadline)
    with pytest.raises(BilibiliBackendError, match="Content-Length"):
        _read_json_response(httpx.Response(200, headers={"Content-Length": "invalid"}), deadline)
    with pytest.raises(TimeoutError):
        _read_json_response(httpx.Response(200, content=b"{}"), time.monotonic() - 1)


@pytest.mark.parametrize("code", [302, 403, 412, 429, 503])
def test_subtitle_response_rejects_redirects_and_errors(code: int) -> None:
    error = BilibiliRateLimitedError if code in {412, 429} else BilibiliBackendError
    with pytest.raises(error) as failure:
        _read_json_response(httpx.Response(code), time.monotonic() + 10)
    assert failure.value.code == f"http_{code}"


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (-1, 2),
        (1, 1),
        (3, 2),
        (float("nan"), 1),
        (0, float("inf")),
        (False, 1),
        ("0", 1),
        (1, 1.0001),
    ],
)
def test_invalid_subtitle_timestamps_fail(start: object, end: object) -> None:
    with pytest.raises(BilibiliBackendError, match="timestamps"):
        _subtitle_srt({"body": [{"from": start, "to": end, "content": "字幕"}]})


@pytest.mark.parametrize("data", [{}, {"body": []}, {"body": [{}]}, {"body": [None]}])
def test_malformed_subtitle_json_fails(data: dict[str, object]) -> None:
    with pytest.raises(BilibiliBackendError):
        _subtitle_srt(data)


@pytest.mark.parametrize("raw", [b"<html>bad gateway</html>", b"[]", b"\xff"])
def test_invalid_json_payload_raises_backend_error(raw: bytes) -> None:
    with pytest.raises(BilibiliBackendError, match="metadata response"):
        _parse_json_object(raw, "metadata response")


@pytest.mark.parametrize("code", [412, 429, -412, -429, "http_412", "http_429"])
def test_rate_limit_errors_stop_existing_queue_contract(code: int | str) -> None:
    error = _upstream_error("metadata", {"code": code})
    assert isinstance(error, BilibiliRateLimitedError)
    assert isinstance(error, RateLimitedError)


@pytest.mark.parametrize("message", ["HTTP Error 412", "HTTP 429", "status_code=412"])
def test_downloader_rate_limit_errors(message: str) -> None:
    assert isinstance(_download_error(f"ERROR: {message}"), BilibiliRateLimitedError)


def test_backend_errors_do_not_expose_auth_values() -> None:
    error = _download_error(
        "SESSDATA=private-session; bili_jct=private-csrf https://hdslb.com/?sign=private-url"
    )
    assert "private-" not in str(error)
    assert not isinstance(error, RateLimitedError)
    upstream = _upstream_error("metadata", {"code": -403, "message": "private-session"})
    assert "private-session" not in str(upstream)
    assert upstream.code == -403


@pytest.mark.parametrize("mode", ["audio", "media"])
def test_download_options_are_accepted_by_installed_yt_dlp(tmp_path: Path, mode: str) -> None:
    item = _item()
    cookies = tmp_path / "cookies.txt" if mode == "audio" else None
    config = BilibiliBackendConfig(cookies_file=cookies, max_download_bytes=123456789)
    args = BilibiliBackend(config, tmp_path)._download_arguments(item, mode, tmp_path)
    assert args[0] == require_program(config.yt_dlp)
    for flag in ("--ignore-config", "--no-plugin-dirs", "--no-warnings", "--no-progress"):
        assert flag in args
    assert args[-2:] == ["--", item.url]
    options = parse_options(args[1:])
    assert options.urls == [item.url]
    opts = options.ydl_opts
    assert opts["noplaylist"] and not opts["ignoreerrors"]
    assert opts["retries"] == opts["extractor_retries"] == opts["fragment_retries"] == 0
    assert opts["socket_timeout"] == 15
    assert opts["ffmpeg_location"] == require_program(config.ffmpeg)
    assert opts["max_filesize"] == config.max_download_bytes
    assert opts["outtmpl"]["default"] == str(tmp_path / f"{item.identity}.%(ext)s")
    if mode == "audio":
        assert opts["cookiefile"] == str(cookies)
        assert opts["format"] == "bestaudio/best"
        assert "--merge-output-format" not in args
    else:
        assert "--cookies" not in args
        assert opts["format"] == "bv*[height<=720]+ba/b[height<=720]/b"
        assert opts["merge_output_format"] == "mp4"


def test_failed_download_removes_only_its_own_directory(tmp_path: Path) -> None:
    config = BilibiliBackendConfig(ffmpeg=str(tmp_path / "missing-ffmpeg"))
    with BilibiliBackend(config, tmp_path) as backend:
        retained = backend.download_root / "retained"
        retained.mkdir()
        with pytest.raises(DependencyError, match="missing-ffmpeg"):
            backend.download(_item(), "audio")
        assert list(backend.download_root.iterdir()) == [retained]


def test_download_rejects_noncanonical_or_mismatched_parts(tmp_path: Path) -> None:
    with BilibiliBackend(BilibiliBackendConfig(), tmp_path) as backend:
        for url in (_VIDEO, f"{_COURSE}?p=1", _COLLECTION, f"{_VIDEO}?p=1&other=2"):
            with pytest.raises(BilibiliBackendError, match="canonical"):
                backend.download(_item().model_copy(update={"url": url}))
        assert not list(backend.download_root.iterdir())


def test_artifact_must_be_single_regular_bounded_media(tmp_path: Path) -> None:
    identity = _item().identity
    path = tmp_path / f"{identity}.mp4"
    with pytest.raises(BilibiliBackendError, match="exactly one"):
        _media_artifact(tmp_path, identity, 3)
    path.touch()
    with pytest.raises(BilibiliBackendError, match="nonempty"):
        _media_artifact(tmp_path, identity, 3)
    path.write_bytes(b"abc")
    assert _media_artifact(tmp_path, identity, 3).path == path
    with pytest.raises(BilibiliBackendError, match="size limit"):
        _media_artifact(tmp_path, identity, 2)
    with pytest.raises(BilibiliBackendError, match="filename"):
        _media_artifact(tmp_path, "unexpected", 3)
    (tmp_path / f"{identity}.m4a").write_bytes(b"abc")
    with pytest.raises(BilibiliBackendError, match="exactly one"):
        _media_artifact(tmp_path, identity, 3)


def test_symbolic_links_cannot_redirect_downloads(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    (tmp_path / "downloads").symlink_to(target, target_is_directory=True)
    with pytest.raises(BilibiliBackendError, match="symbolic"):
        BilibiliBackend(BilibiliBackendConfig(), tmp_path).start()
    outside = tmp_path / "outside"
    outside.write_bytes(b"media")
    identity = _item().identity
    (target / f"{identity}.mp4").symlink_to(outside)
    with pytest.raises(BilibiliBackendError, match="regular"):
        _media_artifact(target, identity, 1024)


def test_backend_rejects_untrusted_cookie_files(tmp_path: Path) -> None:
    cookies = tmp_path / "cookies.txt"
    backend = BilibiliBackend(BilibiliBackendConfig(cookies_file=cookies), tmp_path)
    cookies.write_bytes(b"x" * (1024**2 + 1))
    with pytest.raises(BilibiliBackendError, match="size limit"):
        backend.start()
    cookies.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    if os.name != "nt":
        cookies.chmod(0o644)
        with pytest.raises(BilibiliBackendError, match="private"):
            backend.start()
    link = tmp_path / "linked.txt"
    link.symlink_to(cookies)
    with pytest.raises(BilibiliBackendError, match="regular"):
        BilibiliBackend(BilibiliBackendConfig(cookies_file=link), tmp_path).start()


_live = pytest.mark.skipif(
    os.environ.get("VIDEO_TO_SKILL_TEST_BILIBILI_NETWORK") != "1",
    reason="Requires explicit live Bilibili metadata verification",
)


@_live
def test_real_bilibili_metadata_and_caption_access(tmp_path: Path) -> None:
    with BilibiliBackend(BilibiliBackendConfig(), tmp_path) as backend:
        items = backend.resolve(f"{_VIDEO}?p=1")
        assert len(items) == 1
        assert items[0].cid == "427178148"
        assert items[0].duration == 670
        assert items[0].pubdate == 1634554558
        assert items[0].uploader and items[0].title
        assert backend.resolve("av463665680") == items
        assert backend.resolve("https://b23.tv/BV1vL411G7N7") == items
        captions = backend.download(items[0], "subtitle")
        assert captions.subtitle_status in {"available", "unavailable", "login_required"}
        assert bool(captions.subtitles) == (captions.subtitle_status == "available")
        for path in captions.subtitles:
            assert list(srt.parse(path.read_text(encoding="utf-8")))


@_live
def test_real_bilibili_course_pages_and_aliases(tmp_path: Path) -> None:
    with BilibiliBackend(BilibiliBackendConfig(), tmp_path) as backend:
        items = backend.resolve(_COURSE, batch=True)
        assert len(items) == 41
        assert len({item.cid for item in items}) == 41
        assert [item.url for item in items] == [f"{_COURSE}?p={page}" for page in range(1, 42)]
        assert all(item.duration > 0 for item in items)
        assert backend.resolve(_COURSE) == items[:1]
        assert backend.resolve(f"{_COURSE}?p=2", batch=True) == [items[1]]
        assert items[1].cid == "29068076"
        assert backend.resolve("https://www.bilibili.com/video/av17804799?p=2") == [items[1]]
        assert backend.resolve("https://b23.tv/BV1qW411b7tz?p=2") == [items[1]]


@_live
def test_real_bilibili_collection_total_limit(tmp_path: Path) -> None:
    with (
        BilibiliBackend(BilibiliBackendConfig(max_items=500), tmp_path) as backend,
        pytest.raises(BilibiliBackendError, match="exceeds the item limit 500"),
    ):
        backend.resolve(
            "https://space.bilibili.com/3546619314178489/lists/3221717?type=season",
            batch=True,
        )


@_live
def test_real_bilibili_software_collection_matches_public_archive_order(tmp_path: Path) -> None:
    with BilibiliBackend(BilibiliBackendConfig(task_timeout=180), tmp_path) as backend:
        items = backend.resolve(_COLLECTION, batch=True)
        assert list(dict.fromkeys(item.avid for item in items)) == _COLLECTION_BVIDS
        assert len({item.cid for item in items}) == len(items)
        assert all(item.duration > 0 and item.display_group for item in items)
