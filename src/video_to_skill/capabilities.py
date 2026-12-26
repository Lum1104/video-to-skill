from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path
from typing import Final, NamedTuple
from urllib.parse import urlsplit
from urllib.request import url2pathname

from platformdirs import user_cache_path

from video_to_skill import __version__
from video_to_skill.bilibili_runtime import install_yutto, yutto_ready
from video_to_skill.errors import DependencyError, ProcessingError
from video_to_skill.utils import stable_hash

DISTRIBUTION: Final = "video-to-skill"
INSTALL_TIMEOUT_SECONDS: Final = 1_800.0
PROBE_TIMEOUT_SECONDS: Final = 20.0
_LOCK_POLL_SECONDS: Final = 1.0


class Capability(NamedTuple):
    extra: str
    imports: tuple[str, ...]
    label: str


CAPABILITIES: Final[dict[str, Capability]] = {
    "bilibili": Capability("bilibili", (), "Bilibili acquisition (isolated yutto runtime)"),
    "asr": Capability("asr", ("faster_whisper",), "local speech recognition"),
    "ocr": Capability("ocr", ("rapidocr", "onnxruntime"), "local OCR"),
    "diarization": Capability("diarization", ("whisperx",), "speaker diarization"),
}


def _capability(name: str) -> Capability:
    capability = CAPABILITIES.get(name.casefold())
    if capability is None:
        raise ProcessingError(
            f"Unknown capability '{name}'. Expected one of: {', '.join(sorted(CAPABILITIES))}."
        )
    return capability


def capability_ready(name: str) -> bool:
    """Import the capability's modules in a bounded child process."""

    if name.casefold() == "bilibili":
        return yutto_ready()
    script = (
        "import importlib\n"
        f"for module in {json.dumps(_capability(name).imports)}:\n"
        "    importlib.import_module(module)\n"
    )
    try:
        result = subprocess.run(
            [sys.executable, "-P", "-c", script],
            check=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=PROBE_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def install_arguments(extra: str) -> list[str]:
    """Return pip arguments that add an extra to the installed engine without changing it.

    A PyPI installation pins the running version. An installation from a local directory,
    archive, or repository reuses that same origin, as recorded by pip in direct_url.json.
    """

    try:
        raw = distribution(DISTRIBUTION).read_text("direct_url.json")
    except PackageNotFoundError as exc:
        raise DependencyError(
            f"{DISTRIBUTION} is not installed in this Python environment"
        ) from exc
    if not raw:
        return [f"{DISTRIBUTION}[{extra}]=={__version__}"]
    try:
        origin = json.loads(raw)
        url = str(origin["url"])
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise DependencyError(f"Unreadable installation record for {DISTRIBUTION}") from exc
    directory = origin.get("dir_info")
    if isinstance(directory, dict):
        path = url2pathname(urlsplit(url).path)
        editable = ["--editable"] if directory.get("editable") else []
        return [*editable, f"{path}[{extra}]"]
    repository = origin.get("vcs_info")
    if isinstance(repository, dict):
        url = f"{repository['vcs']}+{url}@{repository['commit_id']}"
    return [f"{DISTRIBUTION}[{extra}] @ {url}"]


def _manual_command(arguments: list[str]) -> str:
    quoted = " ".join(f'"{item}"' if any(c in item for c in " []@") else item for item in arguments)
    return f"{sys.executable} -m pip install {quoted}"


@contextmanager
def _environment_lock() -> Iterator[None]:
    """Serialize pip runs that target this Python environment."""

    directory = user_cache_path(DISTRIBUTION) / "locks"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"capabilities-{stable_hash(sys.prefix, length=16)}.lock"
    deadline = time.monotonic() + INSTALL_TIMEOUT_SECONDS
    while True:
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            break
        except FileExistsError:
            with suppress(OSError):
                if time.time() - path.stat().st_mtime > INSTALL_TIMEOUT_SECONDS:
                    path.unlink()
                    continue
            if time.monotonic() >= deadline:
                raise DependencyError(
                    f"Another capability installation holds {path}; retry when it finishes"
                ) from None
            time.sleep(_LOCK_POLL_SECONDS)
    try:
        os.write(descriptor, str(os.getpid()).encode())
        os.close(descriptor)
        yield
    finally:
        with suppress(OSError):
            Path(path).unlink()


def ensure_capability(name: str) -> str:
    """Make an optional capability importable; return `ready` or `installed`."""

    if name.casefold() == "bilibili":
        return install_yutto()
    capability = _capability(name)
    if capability_ready(name):
        return "ready"
    arguments = install_arguments(capability.extra)
    manual = _manual_command(arguments)
    with _environment_lock():
        if capability_ready(name):
            return "ready"
        command = [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "--no-input",
            *arguments,
        ]
        try:
            result = subprocess.run(
                command,
                check=False,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=INSTALL_TIMEOUT_SECONDS,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise DependencyError(
                f"Could not install {capability.label}: {exc}. Run it yourself: {manual}"
            ) from exc
        if result.returncode != 0:
            if "No module named pip" in result.stderr:
                raise DependencyError(
                    f"Could not install {capability.label}: this Python environment has no "
                    f"pip. Add it with `{sys.executable} -m ensurepip`, then retry."
                )
            reason = (result.stderr.strip().splitlines() or ["pip failed"])[-1]
            raise DependencyError(
                f"Could not install {capability.label}: {reason}. Run it yourself: {manual}"
            )
        if not capability_ready(name):
            raise DependencyError(
                f"{capability.label} was installed but its modules still fail to import. "
                f"Reinstall it: {manual}"
            )
    return "installed"
