from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from video_to_skill import __version__, capabilities
from video_to_skill.errors import DependencyError, ProcessingError


class _Distribution:
    def __init__(self, direct_url: dict[str, Any] | None) -> None:
        self._direct_url = direct_url

    def read_text(self, name: str) -> str | None:
        assert name == "direct_url.json"
        return None if self._direct_url is None else json.dumps(self._direct_url)


def _installed_from(monkeypatch: pytest.MonkeyPatch, direct_url: dict[str, Any] | None) -> None:
    monkeypatch.setattr(capabilities, "distribution", lambda name: _Distribution(direct_url))


def test_pypi_installation_pins_the_running_version(monkeypatch: pytest.MonkeyPatch) -> None:
    _installed_from(monkeypatch, None)
    assert capabilities.install_arguments("asr") == [f"video-to-skill[asr]=={__version__}"]


def test_local_and_repository_installations_reuse_their_origin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _installed_from(monkeypatch, {"url": tmp_path.as_uri(), "dir_info": {"editable": True}})
    assert capabilities.install_arguments("ocr") == ["--editable", f"{tmp_path}[ocr]"]

    _installed_from(monkeypatch, {"url": tmp_path.as_uri(), "dir_info": {}})
    assert capabilities.install_arguments("ocr") == [f"{tmp_path}[ocr]"]

    _installed_from(
        monkeypatch,
        {
            "url": "https://github.com/Lum1104/video-to-skill",
            "vcs_info": {"vcs": "git", "commit_id": "abc123"},
        },
    )
    assert capabilities.install_arguments("asr") == [
        "video-to-skill[asr] @ git+https://github.com/Lum1104/video-to-skill@abc123"
    ]

    _installed_from(monkeypatch, {"url": "file:///tmp/video_to_skill.whl", "archive_info": {}})
    assert capabilities.install_arguments("asr") == [
        "video-to-skill[asr] @ file:///tmp/video_to_skill.whl"
    ]


def _fake_pip(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    returncode: int = 0,
    stderr: str = "",
    importable_after: bool = True,
) -> list[list[str]]:
    """Replace child processes: the import probe succeeds only after a successful pip run."""

    calls: list[list[str]] = []
    state = {"installed": False}
    monkeypatch.setattr(capabilities, "user_cache_path", lambda name: tmp_path / "cache")
    _installed_from(monkeypatch, None)

    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "pip" in command:
            calls.append(command)
            state["installed"] = returncode == 0 and importable_after
            return subprocess.CompletedProcess(command, returncode, "", stderr)
        return subprocess.CompletedProcess(command, 0 if state["installed"] else 1)

    monkeypatch.setattr(capabilities.subprocess, "run", run)
    return calls


def test_missing_capability_is_installed_once_into_this_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = _fake_pip(monkeypatch, tmp_path)

    assert capabilities.ensure_capability("ASR") == "installed"
    assert calls == [
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "--no-input",
            f"video-to-skill[asr]=={__version__}",
        ]
    ]
    assert capabilities.ensure_capability("asr") == "ready"
    assert len(calls) == 1
    assert not list((tmp_path / "cache" / "locks").iterdir())


def test_failed_installation_reports_the_command_to_run_by_hand(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _fake_pip(monkeypatch, tmp_path, returncode=1, stderr=f"{sys.executable}: No module named pip")
    with pytest.raises(DependencyError) as no_pip:
        capabilities.ensure_capability("ocr")
    assert "-m ensurepip" in str(no_pip.value)

    _fake_pip(monkeypatch, tmp_path, returncode=1, stderr="noise\nERROR: No matching distribution")
    with pytest.raises(DependencyError) as failed:
        capabilities.ensure_capability("ocr")
    assert "No matching distribution" in str(failed.value)
    assert f'-m pip install "video-to-skill[ocr]=={__version__}"' in str(failed.value)

    _fake_pip(monkeypatch, tmp_path, importable_after=False)
    with pytest.raises(DependencyError, match="still fail to import"):
        capabilities.ensure_capability("ocr")
    assert not list((tmp_path / "cache" / "locks").iterdir())


@pytest.mark.parametrize("name", ["vision", "bilibili"])
def test_unknown_capability_is_rejected(name: str) -> None:
    with pytest.raises(ProcessingError, match="asr, diarization, ocr"):
        capabilities.ensure_capability(name)
