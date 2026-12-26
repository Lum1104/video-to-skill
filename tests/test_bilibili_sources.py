import os
import tomllib
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from video_to_skill import secure_fs
from video_to_skill.analysis_depth import resolve_analysis_depth, resolve_workspace_analysis_depth
from video_to_skill.authentication import bilibili_auth_file, browser_cookie_session
from video_to_skill.bilibili_backend import BilibiliItem
from video_to_skill.config import Settings
from video_to_skill.errors import ProcessingError, SourceError
from video_to_skill.models import (
    CaptionTrack,
    MaterializedSource,
    SourceDescriptor,
    SourceKind,
    SourcePlatform,
    TranscriptOrigin,
)
from video_to_skill.sources import (
    BilibiliSourceAdapter,
    _captions,
    _source_from_bilibili,
    source_cache_identity,
)
from video_to_skill.transcript import (
    FasterWhisperTranscriber,
    _whisper_language_code,
    best_caption,
    explicit_asr_enabled,
    parse_caption,
    prepare_asr_language,
    transcribe,
)


def _assert_private_permissions(path: Path, mode: int) -> None:
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == mode
        return
    import win32security

    actual = win32security.GetNamedSecurityInfo(
        str(path),
        win32security.SE_FILE_OBJECT,
        win32security.OWNER_SECURITY_INFORMATION | win32security.DACL_SECURITY_INFORMATION,
    )
    expected = secure_fs._windows_private_descriptor(mode)
    assert actual.GetSecurityDescriptorControl()[0] & win32security.SE_DACL_PROTECTED
    assert actual.GetSecurityDescriptorOwner() == expected.GetSecurityDescriptorOwner()
    assert actual.GetSecurityDescriptorDacl().GetAceCount() == 1
    expected_entry = expected.GetSecurityDescriptorDacl().GetAce(0)
    assert actual.GetSecurityDescriptorDacl().GetAce(0) == expected_entry


def test_bilibili_atomic_identity_retains_selected_page() -> None:
    item = BilibiliItem(
        avid="42",
        cid="1234",
        url="https://www.bilibili.com/video/av42?p=2",
        name="第二节教程",
        title="软件教程",
        cover_url="",
        planned_path="第二节教程",
        duration=120,
        display_group="课程合集",
    )
    source = _source_from_bilibili(item, 2, 3)
    assert source.id == "bilibili-cid1234"
    assert source.canonical_url == item.url
    assert source.metadata["avid"] == "42"
    assert source.metadata["cid"] == "1234"
    assert source.metadata["page"] == 2
    assert source.kind == SourceKind.COURSE
    assert source.playlist_index == 2
    assert source.metadata["caption_status"] == "uninspected"
    assert source.title == "软件教程 — 第二节教程"
    alias = item.model_copy(
        update={"avid": "BV1xx411c7mD", "url": "https://www.bilibili.com/video/BV1xx411c7mD?p=2"}
    )
    assert source_cache_identity(source) == source_cache_identity(
        _source_from_bilibili(alias, 2, 3)
    )


def test_bilibili_missing_duration_stops_source_creation() -> None:
    item = BilibiliItem(
        avid="42",
        cid="1234",
        url="https://www.bilibili.com/video/av42",
        name="教程",
        title="教程",
        cover_url="",
        planned_path="教程",
    )
    with pytest.raises(SourceError, match="duration"):
        _source_from_bilibili(item, 1, 1)


def test_bilibili_acquired_captions_preserve_inspection_contract() -> None:
    item = BilibiliItem(
        avid="42",
        cid="1234",
        url="https://www.bilibili.com/video/av42?p=2",
        name="第二节教程",
        title="软件教程",
        cover_url="",
        planned_path="第二节教程",
        duration=120,
    )
    source = _source_from_bilibili(item, 2, 3)
    settings = Settings()
    contract = resolve_analysis_depth([source], [], settings)
    assert source.inspection_captions == ()
    source.captions = [CaptionTrack(language="zh", extension="srt", filename="captions.zh.srt")]
    source.metadata["caption_status"] = "available"
    restored = SourceDescriptor.model_validate_json(source.model_dump_json())
    assert restored.captions
    assert (
        resolve_workspace_analysis_depth(contract, [restored], [], settings, refresh=False)
        == contract
    )
    restored.duration = 121
    with pytest.raises(ProcessingError, match="Source inventory"):
        resolve_workspace_analysis_depth(contract, [restored], [], settings, refresh=False)


@pytest.mark.parametrize("platform", [SourcePlatform.YOUTUBE, SourcePlatform.BILIBILI])
def test_sources_without_bilibili_inspection_snapshot_preserve_caption_checks(
    platform: SourcePlatform,
) -> None:
    source = SourceDescriptor(
        id="source",
        platform=platform,
        locator="https://example.invalid/video",
        title="教程",
        duration=120,
        inspection_captions=() if platform == SourcePlatform.YOUTUBE else None,
    )
    settings = Settings()
    contract = resolve_analysis_depth([source], [], settings)
    source.captions = [CaptionTrack(language="zh", extension="srt")]
    with pytest.raises(ProcessingError, match="Source inventory"):
        resolve_workspace_analysis_depth(contract, [source], [], settings, refresh=False)


@pytest.mark.parametrize("platform", [SourcePlatform.YOUTUBE, SourcePlatform.LOCAL])
def test_inspection_snapshot_preserves_existing_source_cache_identity(
    platform: SourcePlatform,
) -> None:
    source = SourceDescriptor(
        id="source",
        platform=platform,
        locator="original-source",
        title="教程",
        duration=120,
        captions=[CaptionTrack(language="en", extension="vtt")],
    )
    expected = {
        "id": "source",
        "platform": platform.value,
        "canonical_url": None,
        "duration": 120,
        "chapters": [],
        "captions": [{"language": "en", "extension": "vtt", "automatic": False}],
        "upload_date": None,
        "release_timestamp": None,
        "local_sidecar_captions": None,
    }
    assert source_cache_identity(source) == expected
    source.inspection_captions = ()
    assert source_cache_identity(source) == expected


def test_bilibili_source_inputs_and_speech_track_filtering() -> None:
    adapter = BilibiliSourceAdapter()
    for locator in (
        "BV1xx411c7mD",
        "av42",
        "https://www.bilibili.com/video/av42?p=2",
        "https://b23.tv/example",
        "https://space.bilibili.com/42/lists/100?type=series",
    ):
        assert adapter.accepts(locator)
    assert not adapter.accepts("https://bilibili.com.example.invalid/video/av42")
    assert not adapter.accepts("https://user:secret@bilibili.com/video/av42")
    assert _captions({"subtitles": {"danmaku": [{"ext": "xml"}]}}) == []


def test_bilibili_captions_preserve_language_origin_and_time_bounds(tmp_path: Path) -> None:
    caption_path = tmp_path / "captions.ai-zh.srt"
    caption_path.write_text(
        "1\n00:00:01,250 --> 00:00:03,500\n打开设置窗口并选择显示选项。\n\n",
        encoding="utf-8",
    )
    source = SourceDescriptor(
        id="bilibili-cid1234",
        platform=SourcePlatform.BILIBILI,
        locator="https://www.bilibili.com/video/av42?p=2",
        title="教程",
        duration=10,
        captions=[
            CaptionTrack(
                language="zh",
                raw_language="ai-zh",
                extension="srt",
                automatic=True,
                filename=caption_path.name,
            )
        ],
    )
    materialized = MaterializedSource(
        source=source,
        directory=tmp_path,
        caption_paths=[caption_path],
        content_hash="caption-evidence",
    )
    segments, selected, _warnings = best_caption(materialized, "zh")
    assert selected == caption_path
    assert segments[0].language == "zh"
    assert segments[0].origin == TranscriptOrigin.AUTO_CAPTION
    assert (segments[0].start, segments[0].end) == (1.25, 3.5)
    with pytest.raises(ProcessingError, match="exceed video duration"):
        parse_caption(
            caption_path,
            source_id=source.id,
            language="zh",
            origin=TranscriptOrigin.AUTO_CAPTION,
            duration=1,
        )


def test_bilibili_asr_requires_explicit_configuration() -> None:
    assert not explicit_asr_enabled(Settings())
    assert not explicit_asr_enabled(Settings(asr_provider="none"))
    assert explicit_asr_enabled(Settings(asr_provider="auto"))
    assert explicit_asr_enabled(Settings(asr_provider="faster-whisper"))
    assert not explicit_asr_enabled(Settings().model_copy(update={"language": "zh"}))


@pytest.mark.parametrize(
    ("language", "expected"),
    [("zh-CN", "zh"), ("zh-Hans", "zh"), ("en-US", "en"), ("zh", "zh")],
)
def test_bilibili_asr_uses_supported_primary_language(language: str, expected: str) -> None:
    pytest.importorskip("faster_whisper.tokenizer")
    assert _whisper_language_code(language) == expected
    track = CaptionTrack(language=language, raw_language=language, extension="srt")
    source = SourceDescriptor(
        id="bilibili-cid1234",
        platform=SourcePlatform.BILIBILI,
        locator="https://www.bilibili.com/video/av42",
        title="教程",
        language=language,
        captions=[track],
    )
    assert prepare_asr_language(source, Settings(), FasterWhisperTranscriber()) == expected
    assert source.language == language
    assert track.language == language
    assert track.raw_language == language


@pytest.mark.parametrize("language", ["und", "qzz", "eo", "not a language"])
def test_bilibili_asr_rejects_unknown_or_unsupported_language(language: str) -> None:
    pytest.importorskip("faster_whisper.tokenizer")
    with pytest.raises(ProcessingError):
        _whisper_language_code(language)


def test_bilibili_invalid_asr_language_stops_before_audio_extraction(tmp_path: Path) -> None:
    pytest.importorskip("faster_whisper.tokenizer")
    source = SourceDescriptor(
        id="bilibili-cid1234",
        platform=SourcePlatform.BILIBILI,
        locator="https://www.bilibili.com/video/av42",
        title="教程",
        duration=120,
        language="not a language",
    )
    materialized = MaterializedSource(
        source=source,
        directory=tmp_path,
        media_path=tmp_path / "not-downloaded.m4a",
        content_hash="no-media",
    )
    with pytest.raises(ProcessingError, match="recognized language code"):
        transcribe(materialized, Settings(asr_provider="faster-whisper"))
    assert not (tmp_path / "audio-16khz.wav").exists()


def test_bilibili_asr_preserves_explicit_language_detection() -> None:
    assert _whisper_language_code(None) is None
    assert _whisper_language_code("auto") is None


def test_existing_platform_asr_language_remains_unchanged() -> None:
    source = SourceDescriptor(
        id="source",
        platform=SourcePlatform.YOUTUBE,
        locator="https://youtu.be/example",
        title="教程",
        language="zh-CN",
    )
    assert prepare_asr_language(source, Settings(), FasterWhisperTranscriber()) == "zh-CN"


def test_bilibili_authentication_uses_only_authorized_profile_fields(tmp_path: Path) -> None:
    cookie_path = tmp_path / "authorized-cookies.txt"
    cookie_path.write_text(
        "# Netscape HTTP Cookie File\n"
        ".bilibili.com\tTRUE\t/\tTRUE\t0\tSESSDATA\tsession-value\n"
        ".bilibili.com\tTRUE\t/\tTRUE\t0\tbili_jct\tcsrf-value\n"
        ".example.invalid\tTRUE\t/\tTRUE\t0\tSESSDATA\tunrelated-value\n",
        encoding="utf-8",
    )
    settings = Settings(cookies_file=cookie_path, cache_root=tmp_path / "cache")
    with browser_cookie_session(settings, ["https://www.bilibili.com/video/av42"]) as session:
        assert session.cookies_file is not None
        _assert_private_permissions(session.cookies_file, 0o600)
        _assert_private_permissions(session.cookies_file.parent, 0o700)
        with bilibili_auth_file(session, tmp_path / "backend") as profile:
            assert profile is not None
            content = profile.read_text(encoding="utf-8")
            assert tomllib.loads(content) == {
                "profiles": {"default": {"sessdata": "session-value", "bili_jct": "csrf-value"}}
            }
            assert "unrelated-value" not in content
            _assert_private_permissions(profile, 0o600)
            _assert_private_permissions(profile.parent, 0o700)
        assert not profile.exists()
    assert cookie_path.is_file()


def test_anonymous_bilibili_authentication_creates_no_profile(tmp_path: Path) -> None:
    with bilibili_auth_file(Settings(), tmp_path / "backend") as profile:
        assert profile is None
    assert not (tmp_path / "backend").exists()


def test_bilibili_expired_credentials_are_rejected(tmp_path: Path) -> None:
    cookie_path = tmp_path / "expired-cookies.txt"
    cookie_path.write_text(
        "# Netscape HTTP Cookie File\n.bilibili.com\tTRUE\t/\tTRUE\t1\tSESSDATA\texpired-session\n",
        encoding="utf-8",
    )
    with (
        pytest.raises(ProcessingError, match="unexpired Bilibili SESSDATA"),
        bilibili_auth_file(Settings(cookies_file=cookie_path), tmp_path / "backend"),
    ):
        pass


def test_bilibili_cookie_parse_errors_do_not_expose_credentials(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], recwarn: pytest.WarningsRecorder
) -> None:
    cookie_path = tmp_path / "malformed-cookies.txt"
    cookie_path.write_text(
        "# Netscape HTTP Cookie File\n"
        ".bilibili.com\tTRUE\t/\tTRUE\t0\tbili_jct\tretained-private-value\n"
        ".bilibili.com\tTRUE\t/\tTRUE\tinvalid-private-expiry\tSESSDATA\tprivate-session-value\n",
        encoding="utf-8",
    )
    with (
        pytest.raises(ProcessingError, match="could not be parsed") as error,
        bilibili_auth_file(Settings(cookies_file=cookie_path), tmp_path / "backend"),
    ):
        pytest.fail("Malformed cookies must not create an authentication profile")
    rendered = "".join(traceback.format_exception(error.value))
    captured = capsys.readouterr()
    for secret in ("private-session-value", "retained-private-value", "invalid-private-expiry"):
        assert secret not in rendered
        assert secret not in captured.out
        assert secret not in captured.err
    assert error.value.__suppress_context__
    assert error.value.__cause__ is None
    assert len(recwarn) == 0
    assert not (tmp_path / "backend").exists()


def test_bilibili_invalid_cookie_encoding_has_a_safe_error(tmp_path: Path) -> None:
    cookie_path = tmp_path / "invalid-encoding-cookies.txt"
    cookie_path.write_bytes(b"# Netscape HTTP Cookie File\n\xffprivate-session-value\n")
    with (
        pytest.raises(ProcessingError, match="could not be parsed") as error,
        bilibili_auth_file(Settings(cookies_file=cookie_path), tmp_path / "backend"),
    ):
        pytest.fail("Invalid cookie encoding must not create an authentication profile")
    assert "private-session-value" not in "".join(traceback.format_exception(error.value))
    assert error.value.__suppress_context__


def test_concurrent_bilibili_cookie_parse_errors_remain_private(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], recwarn: pytest.WarningsRecorder
) -> None:
    cookie_paths = []
    for index in range(20):
        cookie_path = tmp_path / f"malformed-{index}.txt"
        cookie_path.write_text(
            "# Netscape HTTP Cookie File\n"
            f".bilibili.com\tTRUE\t/\tTRUE\tinvalid-expiry\tSESSDATA\tprivate-cookie-{index}\n",
            encoding="utf-8",
        )
        cookie_paths.append(cookie_path)

    def parse_authorized_file(cookie_path: Path) -> str:
        with (
            pytest.raises(ProcessingError, match="could not be parsed") as error,
            bilibili_auth_file(Settings(cookies_file=cookie_path), tmp_path / "backend"),
        ):
            pytest.fail("Malformed cookies must not create an authentication profile")
        return "".join(traceback.format_exception(error.value))

    with ThreadPoolExecutor(max_workers=4) as executor:
        errors = list(executor.map(parse_authorized_file, cookie_paths))
    captured = capsys.readouterr()
    assert len(errors) == len(cookie_paths)
    assert "private-cookie-" not in "".join(errors) + captured.out + captured.err
    assert "invalid-expiry" not in "".join(errors) + captured.out + captured.err
    assert len(recwarn) == 0
    assert not (tmp_path / "backend").exists()


def test_bare_bilibili_id_triggers_single_cookie_session() -> None:
    from video_to_skill.authentication import _cookie_probe_url

    assert _cookie_probe_url(["BV1vL411G7N7"]) == "https://www.bilibili.com/video/BV1vL411G7N7"
    assert _cookie_probe_url(["av463665680"]) == "https://www.bilibili.com/video/av463665680"


def test_corrupted_yutto_runtime_reports_doctor_warning_without_crashing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from video_to_skill.bilibili_runtime import runtime_directory, yutto_ready
    from video_to_skill.doctor import run_diagnostics

    monkeypatch.setenv("VIDEO_TO_SKILL_YUTTO_ROOT", str(tmp_path / "runtimes"))
    directory = runtime_directory()
    directory.mkdir(parents=True)
    (directory / "video-to-skill-runtime.json").write_text("{broken json", encoding="utf-8")
    assert not yutto_ready()
    diagnostics = run_diagnostics(Settings(cache_root=tmp_path / "cache"))
    bilibili = next(item for item in diagnostics if item.capability == "bilibili")
    assert bilibili.status == "warning"
    assert "ensure-capability bilibili" in bilibili.detail
