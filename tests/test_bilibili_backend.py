import os
import time
from pathlib import Path

import pytest

from video_to_skill.bilibili_backend import (
    BilibiliBackend,
    BilibiliBackendConfig,
    BilibiliBackendError,
    BilibiliRateLimitedError,
    _caption_access,
    _caption_artifacts,
    _collection_page,
    _download_result,
    _expected_video,
    _metadata_items,
    _parse_json_object,
    _private_directory,
    _private_file,
    _redirect_locator,
    _resolved_items,
    _source_locator,
    _upstream_error,
    _validate_url,
    caption_language_matches,
)
from video_to_skill.bilibili_runtime import yutto_command, yutto_ready
from video_to_skill.errors import RateLimitedError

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


def _item(avid: str = "1234", cid: str = "5678", page: int = 1) -> dict[str, object]:
    video_id = avid if avid.startswith("BV") else f"av{avid}"
    return {
        "avid": avid,
        "cid": cid,
        "url": f"https://www.bilibili.com/video/{video_id}?p={page}",
        "name": f"part {page}",
        "title": "course",
        "cover_url": "https://i0.hdslb.com/example.jpg",
        "planned_path": f"course/part-{page}.mp4",
        "duration": 60,
    }


def test_resolved_items_preserve_order_and_atomic_url() -> None:
    items = _resolved_items({"items": [_item(page=2), _item(cid="9012", page=1)]}, 10)
    assert [item.cid for item in items] == ["5678", "9012"]
    assert [item.url.rsplit("=", 1)[1] for item in items] == ["2", "1"]


def test_aliases_share_cid_identity() -> None:
    avid = _resolved_items({"items": [_item()]}, 10)[0]
    bvid = _resolved_items({"items": [_item(avid="BV17x411w7KC")]}, 10)[0]
    assert avid.identity == bvid.identity == "bilibili-cid5678"
    assert avid.avid == "1234"
    assert bvid.avid == "BV17x411w7KC"


def test_partial_resolution_fails_with_upstream_code() -> None:
    with pytest.raises(BilibiliBackendError, match="1 failures") as failure:
        _resolved_items(
            {
                "items": [_item()],
                "failures": [{"type": "PermissionError", "message": "denied", "code": -403}],
            },
            10,
        )
    assert failure.value.code == -403


def test_resolution_limits_and_duplicates() -> None:
    with pytest.raises(BilibiliBackendError, match="item limit"):
        _resolved_items({"items": [_item(), _item(cid="9012")]}, 1)
    with pytest.raises(BilibiliBackendError, match="duplicate"):
        _resolved_items({"items": [_item(), _item()]}, 10)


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
        "https://www.bilibili.com/video/BV1vL411G7N7?p=1&p=2",
        "https://space.bilibili.com/2235963/lists/95081?type=season&sid=3221717",
        "https://space.bilibili.com/2235963/lists/95081?type=season&p=2",
        "https://www.bilibili.com.attacker.invalid/video/BV1vL411G7N7",
        "https://api.bilibili.com/video/BV1vL411G7N7",
    ],
)
def test_source_locator_rejects_ambiguous_or_unsupported_entries(url: str) -> None:
    with pytest.raises(BilibiliBackendError):
        _source_locator(url)


def test_source_locator_normalizes_explicit_season_and_series_entries() -> None:
    canonical = _source_locator("https://space.bilibili.com/2235963/lists/95081?type=season")
    alias = _source_locator("https://space.bilibili.com/2235963/lists?sid=95081&type=season")
    assert canonical == alias
    assert canonical.kind == "season"
    assert canonical.mid == "2235963"
    assert canonical.list_id == "95081"
    series = _source_locator("https://www.bilibili.com/list/2235963?sid=95081")
    assert series.kind == "series"
    assert series.url == "https://space.bilibili.com/2235963/lists/95081?type=series"


def test_short_link_preserves_page_selection_and_rejects_conflicts() -> None:
    original = _source_locator("https://b23.tv/BV1qW411b7tz?p=2")
    intermediate = _redirect_locator(original, "https://b23.tv/BV1qW411b7tz")
    selected = _redirect_locator(intermediate, "https://www.bilibili.com/video/BV1qW411b7tz/")
    assert selected.page == 2
    assert selected.url == "https://www.bilibili.com/video/BV1qW411b7tz?p=2"
    with pytest.raises(BilibiliBackendError, match="conflicting"):
        _redirect_locator(original, "https://www.bilibili.com/video/BV1qW411b7tz?p=1")
    with pytest.raises(BilibiliBackendError, match="cannot select"):
        _redirect_locator(original, "https://space.bilibili.com/2235963/lists/95081?type=season")
    with pytest.raises(BilibiliBackendError):
        _redirect_locator(original, "https://example.invalid/video/BV1qW411b7tz?p=2")


def test_collection_total_is_checked_before_any_archive_processing() -> None:
    locator = _source_locator(
        "https://space.bilibili.com/3546619314178489/lists/3221717?type=season"
    )
    with pytest.raises(BilibiliBackendError, match="total 890 exceeds the item limit 500"):
        _collection_page(
            locator,
            {"page": {"page_num": 1, "page_size": 30, "total": 890}},
            1,
            500,
            None,
        )


def test_collection_page_validates_total_identity_and_archive_count() -> None:
    locator = _source_locator("https://space.bilibili.com/2235963/lists/95081?type=season")
    data = {
        "page": {"page_num": 1, "page_size": 30, "total": 16},
        "meta": {"mid": 2235963, "season_id": 95081, "total": 16},
        "archives": [{"bvid": bvid} for bvid in _COLLECTION_BVIDS],
    }
    assert _collection_page(locator, data, 1, 500, None) == (16, _COLLECTION_BVIDS)
    with pytest.raises(BilibiliBackendError, match="incomplete"):
        _collection_page(
            locator, {**data, "archives": [{"bvid": _COLLECTION_BVIDS[0]}]}, 1, 500, None
        )
    with pytest.raises(BilibiliBackendError, match="changed during pagination"):
        _collection_page(locator, data, 1, 500, 17)
    with pytest.raises(BilibiliBackendError, match="does not match"):
        _collection_page(
            locator,
            {**data, "meta": {"mid": 2235963, "season_id": 95082, "total": 16}},
            1,
            500,
            None,
        )


def test_request_disables_unrequested_resources(tmp_path: Path) -> None:
    backend = BilibiliBackend(BilibiliBackendConfig(), tmp_path)
    request = backend._request(
        "https://b23.tv/example", batch=True, episodes="2~4", mode="subtitle"
    )
    assert request["resources"] == {
        "video": False,
        "audio": False,
        "subtitle": True,
        "subtitle_languages": None,
        "danmaku": False,
        "metadata": False,
        "cover": False,
        "chapter_info": False,
        "save_cover": False,
    }
    assert request["selection"]["episodes"] == "2~4"
    assert request["scope"]["batch"] is True
    assert request["access"]["login_strict"] is False
    assert request["stream"]["video_quality"] == 64


def test_explicit_profile_requires_valid_login(tmp_path: Path) -> None:
    config = BilibiliBackendConfig(auth_file=tmp_path / "auth.toml", auth_profile="course")
    backend = BilibiliBackend(config, tmp_path)
    request = backend._request(
        "https://www.bilibili.com/video/av1234", batch=False, episodes=None, mode="audio"
    )
    assert request["access"] == {"auth_profile": "course", "login_strict": True}
    assert request["resources"]["audio"] is True
    assert request["resources"]["video"] is False


def test_subtitle_result_uses_artifacts_and_language(tmp_path: Path) -> None:
    subtitle = tmp_path / "lesson.中文\uff08自动生成\uff09.srt"
    subtitle.write_text("1\n00:00:00,000 --> 00:00:01,000\n字幕\n", encoding="utf-8")
    result = _download_result(
        "task-1",
        {
            "items": [
                {
                    "state": "skipped",
                    "skip_reason": "no_media_stream",
                    "output_path": str(tmp_path / "absent.mp4"),
                    "artifacts": [{"kind": "subtitle", "path": str(subtitle)}],
                }
            ]
        },
        tmp_path,
        "subtitle",
        1024,
    )
    assert result.subtitles == (subtitle,)
    assert result.media_path is None
    status, tracks = _caption_access(
        {
            "need_login_subtitle": False,
            "subtitle": {
                "subtitles": [
                    {
                        "lan": "ai-zh",
                        "lan_doc": "中文\uff08自动生成\uff09",
                        "ai_type": 1,
                        "subtitle_url": "//example.invalid/subtitle.json",
                    }
                ]
            },
        },
        authenticated=False,
        language="zh",
    )
    assert status == "available"
    enriched = _caption_artifacts(result, tracks)
    assert enriched.artifacts[0].raw_language == "ai-zh"
    assert enriched.artifacts[0].language == "zh"
    assert enriched.artifacts[0].name == "中文\uff08自动生成\uff09"
    assert enriched.artifacts[0].automatic is True
    assert enriched.subtitle_status == "available"


def test_artifact_projection_preserves_empty_subtitle_result(tmp_path: Path) -> None:
    result = _download_result(
        "task-1", {"items": [{"state": "done", "artifacts": []}]}, tmp_path, "subtitle", 1024
    )
    assert result.subtitles == ()
    assert result.subtitle_status == "not_requested"
    with pytest.raises(BilibiliBackendError, match="exactly one item"):
        _download_result("task-1", {"items": []}, tmp_path, "subtitle", 1024)


def test_artifact_existence_and_size_are_required(tmp_path: Path) -> None:
    media = tmp_path / "lesson.mp4"
    result = {"items": [{"state": "done", "artifacts": [{"kind": "media", "path": str(media)}]}]}
    with pytest.raises(FileNotFoundError):
        _download_result("task-1", result, tmp_path, "media", 2)
    media.write_bytes(b"abc")
    with pytest.raises(BilibiliBackendError, match="size limit"):
        _download_result("task-1", result, tmp_path, "media", 2)
    assert _download_result("task-1", result, tmp_path, "media", 3).media_path == media


def test_artifact_paths_cannot_escape_download_directory(tmp_path: Path) -> None:
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"media")
    root = tmp_path / "downloads"
    root.mkdir()
    result = {"items": [{"state": "done", "artifacts": [{"kind": "media", "path": str(outside)}]}]}
    with pytest.raises(BilibiliBackendError, match="outside"):
        _download_result("task-1", result, root, "media", 1024)


def test_artifact_paths_reject_symlinks(tmp_path: Path) -> None:
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"media")
    root = tmp_path / "downloads"
    root.mkdir()
    link = root / "linked.mp4"
    link.symlink_to(outside)
    result = {"items": [{"state": "done", "artifacts": [{"kind": "media", "path": str(link)}]}]}
    with pytest.raises(BilibiliBackendError, match="symbolic links"):
        _download_result("task-1", result, root, "media", 1024)


def test_private_file_does_not_overwrite_existing_content(tmp_path: Path) -> None:
    path = tmp_path / "token"
    _private_file(path, "original")
    assert path.read_text(encoding="utf-8") == "original"
    with pytest.raises(FileExistsError):
        _private_file(path, "replacement")
    assert path.read_text(encoding="utf-8") == "original"


def test_private_directory_rejects_linked_parent(tmp_path: Path) -> None:
    destination = tmp_path / "destination"
    destination.mkdir()
    parent = tmp_path / "linked-parent"
    parent.symlink_to(destination, target_is_directory=True)
    with pytest.raises(OSError):
        _private_directory(parent / "session")
    assert not (destination / "session").exists()


def test_private_directory_creates_and_reuses_private_directory(tmp_path: Path) -> None:
    target = tmp_path / "private-session"
    _private_directory(target)
    assert target.is_dir()
    _private_directory(target, exist_ok=True)
    with pytest.raises(FileExistsError):
        _private_directory(target, exist_ok=False)


def test_short_link_locator_omits_empty_query_separator() -> None:
    locator = _source_locator("https://b23.tv/BV1vL411G7N7")
    assert locator.url == "https://b23.tv/BV1vL411G7N7"


def test_caption_language_matches_bcp47_tags_and_rejects_conflicting_regions() -> None:
    assert caption_language_matches("ai-zh", "zh", "zh-CN")
    assert caption_language_matches("ai-zh", "zh", "zh-Hans")
    assert caption_language_matches("zh-CN", "zh-CN", "zh")
    assert not caption_language_matches("zh-CN", "zh-CN", "zh-TW")
    assert not caption_language_matches("en", "en", "zh-CN")


def test_invalid_json_payload_raises_backend_error() -> None:
    with pytest.raises(BilibiliBackendError, match="metadata response"):
        _parse_json_object(b"<html>bad gateway</html>", "metadata response")


@pytest.mark.parametrize("code", [412, 429, -412, -429, "http_412", "http_429"])
def test_rate_limit_errors_stop_existing_queue_contract(code: int | str) -> None:
    error = _upstream_error("metadata", {"code": code})
    assert isinstance(error, BilibiliRateLimitedError)
    assert isinstance(error, RateLimitedError)


def test_backend_errors_do_not_expose_auth_values() -> None:
    error = BilibiliBackendError("SESSDATA=private-session; bili_jct=private-csrf")
    assert "private-session" not in str(error)
    assert "private-csrf" not in str(error)
    upstream = _upstream_error("task", {"code": 17, "message": "private-session"})
    assert "private-session" not in str(upstream)


def _video_metadata() -> dict[str, object]:
    return {
        "bvid": "BV1vL411G7N7",
        "aid": 463665680,
        "videos": 1,
        "pubdate": 1634554558,
        "pages": [
            {
                "cid": 427178148,
                "page": 1,
                "from": "vupload",
                "part": "如何为你的B站视频添加进度条",
                "duration": 670,
            }
        ],
    }


def test_metadata_normalizes_bv_and_av_aliases_identically() -> None:
    avid_items = _resolved_items({"items": [_item(avid="463665680", cid="427178148")]}, 10)
    bvid_items = _resolved_items({"items": [_item(avid="BV1vL411G7N7", cid="427178148")]}, 10)
    avid_items[0] = avid_items[0].model_copy(update={"tags": ("教学", "BILIBILI")})
    bvid_items[0] = bvid_items[0].model_copy(update={"tags": ("BILIBILI", "教学")})
    metadata = _video_metadata()
    canonical_avid = _metadata_items(avid_items, {"463665680": metadata})[0]
    canonical_bvid = _metadata_items(bvid_items, {"BV1vL411G7N7": metadata})[0]
    assert canonical_avid.model_dump() == canonical_bvid.model_dump()
    assert canonical_avid.avid == "BV1vL411G7N7"
    assert canonical_avid.url == "https://www.bilibili.com/video/BV1vL411G7N7?p=1"
    assert canonical_avid.identity == "bilibili-cid427178148"


def test_expected_video_requires_complete_contiguous_page_metadata() -> None:
    metadata = _video_metadata()
    assert _expected_video(metadata, "463665680") == ("BV1vL411G7N7", ["427178148"])
    with pytest.raises(BilibiliBackendError, match="incomplete page list"):
        _expected_video({**metadata, "videos": 2}, "463665680")
    with pytest.raises(BilibiliBackendError, match="unordered pages"):
        _expected_video({**metadata, "pages": [{"page": 2, "cid": 427178148}]}, "463665680")


def test_metadata_matches_atomic_cid_and_requires_duration() -> None:
    items = _resolved_items({"items": [_item(avid="463665680", cid="427178148")]}, 10)
    metadata = _video_metadata()
    enriched = _metadata_items(items, {"463665680": metadata})
    assert enriched[0].duration == 670
    assert enriched[0].pubdate == 1634554558
    with pytest.raises(BilibiliBackendError, match="resolved cid"):
        _metadata_items(items, {"463665680": {**metadata, "pages": []}})
    with pytest.raises(BilibiliBackendError, match="duration"):
        _metadata_items(
            items,
            {
                "463665680": {
                    **metadata,
                    "pages": [{"cid": 427178148, "page": 1, "duration": 0}],
                }
            },
        )


def test_metadata_rejects_unrelated_video_aliases() -> None:
    items = _resolved_items({"items": [_item(avid="463665680", cid="427178148")]}, 10)
    metadata = {**_video_metadata(), "aid": 1}
    with pytest.raises(BilibiliBackendError, match="video identifier"):
        _metadata_items(items, {"463665680": metadata})
    mismatched_url = items[0].model_copy(update={"url": "https://www.bilibili.com/video/av1?p=1"})
    with pytest.raises(BilibiliBackendError, match="video URL"):
        _metadata_items([mismatched_url], {"463665680": _video_metadata()})


@pytest.mark.parametrize("page_query", ["p=2", "p=1&p=2", "p=0", "p=", "p=-1"])
def test_metadata_rejects_mismatched_or_ambiguous_pages(page_query: str) -> None:
    item = _resolved_items({"items": [_item(avid="463665680", cid="427178148")]}, 10)[0]
    item = item.model_copy(
        update={"url": f"https://www.bilibili.com/video/av463665680?{page_query}"}
    )
    with pytest.raises(BilibiliBackendError, match="page"):
        _metadata_items([item], {"463665680": _video_metadata()})


def test_metadata_defaults_missing_page_to_first_page() -> None:
    item = _resolved_items({"items": [_item(avid="463665680", cid="427178148")]}, 10)[0]
    item = item.model_copy(update={"url": "https://www.bilibili.com/video/av463665680/"})
    result = _metadata_items([item], {"463665680": _video_metadata()})[0]
    assert result.url == "https://www.bilibili.com/video/BV1vL411G7N7?p=1"


def test_caption_access_distinguishes_login_gate_from_empty_tracks() -> None:
    data = {"need_login_subtitle": True, "login_mid": 0, "subtitle": {"subtitles": []}}
    assert _caption_access(data, authenticated=False, language=None) == ("login_required", [])
    with pytest.raises(BilibiliBackendError) as failure:
        _caption_access(data, authenticated=True, language=None)
    assert failure.value.code == "authentication_failed"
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


def test_caption_download_must_match_all_selected_tracks(tmp_path: Path) -> None:
    _, tracks = _caption_access(
        {
            "need_login_subtitle": False,
            "subtitle": {
                "subtitles": [
                    {
                        "lan": "en",
                        "lan_doc": "English",
                        "ai_type": 0,
                        "subtitle_url": "//example.invalid/subtitle.json",
                    }
                ]
            },
        },
        authenticated=False,
        language="en",
    )
    assert tracks[0].automatic is False
    downloaded = _download_result(
        "task-1", {"items": [{"state": "done", "artifacts": []}]}, tmp_path, "subtitle", 1024
    )
    with pytest.raises(BilibiliBackendError, match="every requested track"):
        _caption_artifacts(downloaded, tracks)


def test_caption_origin_requires_upstream_evidence() -> None:
    data = {
        "need_login_subtitle": False,
        "subtitle": {
            "subtitles": [
                {
                    "lan": "en",
                    "lan_doc": "English",
                    "subtitle_url": "//example.invalid/subtitle.json",
                }
            ]
        },
    }
    with pytest.raises(BilibiliBackendError, match="origin metadata"):
        _caption_access(data, authenticated=False, language=None)


@pytest.mark.skipif(
    os.environ.get("VIDEO_TO_SKILL_TEST_YUTTO") != "1",
    reason="Requires the installed pinned yutto runtime",
)
def test_real_yutto_service_authenticates_and_cleans_up(tmp_path: Path) -> None:
    assert yutto_ready()
    assert yutto_command()[1:] == ("-I", "-u", "-X", "utf8", "-m", "yutto")
    with BilibiliBackend(BilibiliBackendConfig(), tmp_path) as backend:
        assert backend.info["name"] == "yutto"
        assert backend.info["protocol_version"] == 1
        assert "resolve.start" in backend.info["capabilities"]
        request_id = backend._request_id
        with pytest.raises(TimeoutError):
            backend._rpc("server.info", {}, time.monotonic() - 1)
        assert backend._request_id == request_id
        with pytest.raises(TimeoutError):
            backend._api("/x/web-interface/view", {"aid": "463665680"}, time.monotonic() - 1)
        assert backend._process is not None
        process = backend._process
        assert process.poll() is None
        assert list(tmp_path.glob(".yutto-session-*"))
    assert process.poll() is not None
    assert not list(tmp_path.glob(".yutto-session-*"))


@pytest.mark.skipif(
    os.environ.get("VIDEO_TO_SKILL_TEST_BILIBILI_NETWORK") != "1",
    reason="Requires explicit live Bilibili metadata verification",
)
def test_real_bilibili_metadata_and_caption_access(tmp_path: Path) -> None:
    with BilibiliBackend(BilibiliBackendConfig(), tmp_path) as backend:
        items = backend.resolve("https://www.bilibili.com/video/BV1vL411G7N7?p=1")
        assert len(items) == 1
        assert items[0].cid == "427178148"
        assert items[0].duration == 670
        assert items[0].pubdate == 1634554558
        aliases = backend.resolve("https://www.bilibili.com/video/av463665680?p=1")
        assert len(aliases) == 1
        canonical = items[0].model_dump()
        alias = aliases[0].model_dump()
        differences = {
            name: (value, alias[name]) for name, value in canonical.items() if value != alias[name]
        }
        assert differences == {}
        shortened = backend.resolve("https://b23.tv/BV1vL411G7N7")
        assert len(shortened) == 1
        assert shortened[0].model_dump() == canonical
        status, tracks = backend._probe_captions(items[0], None)
        assert status in {"available", "unavailable", "login_required"}
        assert bool(tracks) == (status == "available")


@pytest.mark.skipif(
    os.environ.get("VIDEO_TO_SKILL_TEST_BILIBILI_NETWORK") != "1",
    reason="Requires explicit live Bilibili course metadata verification",
)
def test_real_bilibili_course_pages_and_aliases(tmp_path: Path) -> None:
    with BilibiliBackend(BilibiliBackendConfig(), tmp_path) as backend:
        items = backend.resolve("https://www.bilibili.com/video/BV1qW411b7tz", batch=True)
        assert len(items) == 41
        assert len({item.cid for item in items}) == 41
        assert [item.url for item in items] == [
            f"https://www.bilibili.com/video/BV1qW411b7tz?p={page}" for page in range(1, 42)
        ]
        assert all(item.duration > 0 for item in items)
        selected = backend.resolve("https://www.bilibili.com/video/BV1qW411b7tz?p=2")
        aliases = backend.resolve("https://www.bilibili.com/video/av17804799?p=2")
        assert len(selected) == len(aliases) == 1
        assert selected[0].cid == aliases[0].cid == items[1].cid == "29068076"
        assert selected[0].model_dump() == aliases[0].model_dump()
        shortened = backend.resolve("https://b23.tv/BV1qW411b7tz?p=2")
        assert len(shortened) == 1
        assert shortened[0].model_dump() == selected[0].model_dump()
        assert selected[0].model_dump(exclude={"planned_path"}) == items[1].model_dump(
            exclude={"planned_path"}
        )


@pytest.mark.skipif(
    os.environ.get("VIDEO_TO_SKILL_TEST_BILIBILI_NETWORK") != "1",
    reason="Requires explicit live Bilibili collection metadata verification",
)
def test_real_bilibili_collection_total_limit_precedes_rpc_resolution(tmp_path: Path) -> None:
    with BilibiliBackend(BilibiliBackendConfig(max_items=500), tmp_path) as backend:
        with pytest.raises(BilibiliBackendError, match="exceeds the item limit 500"):
            backend.resolve(
                "https://space.bilibili.com/3546619314178489/lists/3221717?type=season",
                batch=True,
            )
        assert backend._request_id == 2


@pytest.mark.skipif(
    os.environ.get("VIDEO_TO_SKILL_TEST_BILIBILI_NETWORK") != "1",
    reason="Requires explicit live Bilibili collection order verification",
)
def test_real_bilibili_software_collection_matches_public_archive_order(tmp_path: Path) -> None:
    with BilibiliBackend(BilibiliBackendConfig(task_timeout=180), tmp_path) as backend:
        items = backend.resolve(
            "https://space.bilibili.com/2235963/lists/95081?type=season", batch=True
        )
        assert list(dict.fromkeys(item.avid for item in items)) == _COLLECTION_BVIDS
        assert len({item.cid for item in items}) == len(items)
        assert all(item.duration > 0 for item in items)
