from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

from filelock import FileLock
from platformdirs import user_cache_path

from video_to_skill.errors import DependencyError
from video_to_skill.managed_process import start_managed_process

YUTTO_REVISION = "704f245fad7bcafcc4d8284ee9691c4c0806485e"
YUTTO_SOURCE = f"https://github.com/yutto-dev/yutto/archive/{YUTTO_REVISION}.zip"
INSTALL_TIMEOUT = 1800


def runtime_directory() -> Path:
    parent = (
        Path(
            os.environ.get(
                "VIDEO_TO_SKILL_YUTTO_ROOT", str(user_cache_path("video-to-skill") / "runtimes")
            )
        )
        .expanduser()
        .absolute()
    )
    interpreter = (
        f"py{sys.version_info.major}.{sys.version_info.minor}-{sys.platform}-{platform.machine()}"
    )
    return parent / f"yutto-{YUTTO_REVISION}" / interpreter


def _python(directory: Path) -> Path:
    return directory / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def yutto_runtime_issue(directory: Path | None = None) -> str | None:
    """Return None when ready, 'missing' when absent, or an error detail when broken."""

    target = directory or runtime_directory()
    executable = _python(target)
    receipt = target / "video-to-skill-runtime.json"
    if not target.exists():
        return "missing"
    if not executable.is_file() or not receipt.is_file():
        return f"Incomplete yutto installation at {target}"
    try:
        record = json.loads(receipt.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return f"Unreadable yutto installation record: {receipt}"
    if record != {"revision": YUTTO_REVISION, "source": YUTTO_SOURCE}:
        return f"Unexpected yutto installation record: {receipt}"
    probe = subprocess.run(
        [
            str(executable),
            "-I",
            "-X",
            "utf8",
            "-c",
            "import json; import yutto._core; import yutto.server; "
            "from importlib.metadata import distribution; "
            "origin = json.loads(distribution('yutto').read_text('direct_url.json')); "
            f"assert origin['url'] == {YUTTO_SOURCE!r}",
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=20,
        check=False,
    )
    if probe.returncode:
        return f"Pinned yutto runtime failed its import/origin check: {target}"
    return None


def yutto_ready() -> bool:
    return yutto_runtime_issue() is None


def yutto_command() -> tuple[str, ...]:
    directory = runtime_directory()
    issue = yutto_runtime_issue(directory)
    if issue == "missing":
        raise DependencyError(
            "Bilibili requires its pinned local runtime. "
            "Run `video-to-skill ensure-capability bilibili`."
        )
    if issue is not None:
        raise DependencyError(f"{issue}. Run `video-to-skill ensure-capability bilibili`.")
    return (str(_python(directory)), "-I", "-u", "-X", "utf8", "-m", "yutto")


def _install_command(command: list[str], environment: dict[str, str], log: Path) -> None:
    with log.open("ab") as output:
        process = start_managed_process(
            command,
            environment=environment,
            output=output,
        )
        try:
            status = process.wait(timeout=INSTALL_TIMEOUT)
        finally:
            process.stop_tree()
        if status:
            raise DependencyError(
                f"Pinned yutto installation failed (exit {status}). See {log}. "
                "Building this revision requires a Rust toolchain and a platform C/C++ compiler."
            )


def install_yutto() -> str:
    directory = runtime_directory()
    directory.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(directory.parent / f"{directory.name}.lock"), timeout=INSTALL_TIMEOUT):
        if yutto_runtime_issue(directory) is None:
            return "ready"
        if directory.exists():
            shutil.rmtree(directory)
        temporary = directory.parent / f".install-{directory.name}"
        temporary.mkdir(parents=True, exist_ok=True)
        environment = {
            **os.environ,
            "TMPDIR": str(temporary),
            "TEMP": str(temporary),
            "TMP": str(temporary),
            "PIP_CACHE_DIR": str(temporary / "pip-cache"),
            "CARGO_TARGET_DIR": str(temporary / "cargo-target"),
        }
        log = directory.parent / f"{directory.name}-install.log"
        _install_command([sys.executable, "-I", "-m", "venv", str(directory)], environment, log)
        _install_command(
            [
                str(_python(directory)),
                "-I",
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                "--no-input",
                YUTTO_SOURCE,
            ],
            environment,
            log,
        )
        receipt = directory / "video-to-skill-runtime.json"
        receipt.write_text(
            json.dumps({"revision": YUTTO_REVISION, "source": YUTTO_SOURCE}) + "\n",
            encoding="utf-8",
        )
        issue = yutto_runtime_issue(directory)
        if issue is not None:
            raise DependencyError(issue)
        shutil.rmtree(temporary, ignore_errors=True)
    return "installed"
